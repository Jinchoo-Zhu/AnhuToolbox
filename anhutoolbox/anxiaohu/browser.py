# -*- coding: utf-8 -*-
"""安小护可读取和操作的内嵌 Qt WebEngine 浏览器。"""

import base64
import ipaddress
import json
import mimetypes
import os
import socket
import tempfile
from dataclasses import dataclass, field
from email.message import Message
from urllib.parse import unquote, urlsplit, urlunsplit

from PySide6.QtCore import (
    QEvent, QFileInfo, QObject, QSize, QStandardPaths, Qt, QTimer, QUrl,
    Signal,
)
from PySide6.QtGui import QDesktopServices, QIcon, QKeySequence, QShortcut
from PySide6.QtNetwork import (
    QHostInfo, QNetworkAccessManager, QNetworkReply, QNetworkRequest,
)
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileIconProvider, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow,
    QProgressBar, QPushButton, QScrollArea, QStackedWidget, QTabBar,
    QToolButton, QVBoxLayout, QWidget,
)
from PySide6.QtWebEngineCore import (
    QWebEngineDownloadRequest, QWebEnginePage, QWebEngineProfile,
    QWebEngineSettings, QWebEngineUrlRequestInterceptor,
)
from PySide6.QtWebEngineWidgets import QWebEngineView

from .agent_policy import PERMISSION_SCOPE_FULL, permission_scope
from .agent_runtime import (
    AgentRuntimeError, PERMISSION_READ_ONLY, normalize_workspace_root,
    permission_mode, resolve_workspace_path,
)
from .browser_policy import (
    BrowserPolicyError, is_allowed_resource_scheme,
    is_public_ip_address, normalize_agent_url, normalize_element_ref,
    normalize_fill_text,
)
from ..ui.styles import _find_assets_dir
from ..core.version import __version__
from ..core.path_actions import reveal_path
from ..ui.ui_tokens import AGENT_BROWSER_STYLE


_MAX_PAGE_TEXT = 12_000
_MAX_SNAPSHOT_CHARS = 18_000
_MAX_ELEMENTS = 80
_MAX_TABS = 12
_ACTION_TIMEOUT_MS = 30_000
_DIRECT_DOWNLOAD_TIMEOUT_MS = 10 * 60 * 1000
_MAX_DIRECT_REDIRECTS = 10
_DOWNLOAD_TRIGGER_MS = 2_500
_MAX_AGENT_UPLOAD_BYTES = 16 * 1024 * 1024
_LOCAL_NAME_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home",
    ".home.arpa",
    ".corp",
)
_WINDOWS_RESERVED_DOWNLOAD_NAMES = {
    "AUX", "CON", "NUL", "PRN",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7",
    "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7",
    "LPT8", "LPT9",
}


class BrowserUrlError(ValueError):
    pass


def sanitize_download_file_name(value):
    """把网页建议的文件名转换成 Downloads 目录内的安全文件名。"""
    text = str(value or "").replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = []
    for char in text:
        if ord(char) < 32 or char in '<>:"/\\|?*':
            cleaned.append("_")
        else:
            cleaned.append(char)
    text = "".join(cleaned).strip(" .")
    if not text or text in (".", ".."):
        return "download.bin"
    stem, suffix = os.path.splitext(text)
    if stem.upper() in _WINDOWS_RESERVED_DOWNLOAD_NAMES:
        stem = "_" + stem
    maximum = 180
    if len(stem) + len(suffix) > maximum:
        stem = stem[:max(1, maximum - len(suffix))]
    candidate = (stem + suffix).strip(" .")
    return candidate or "download.bin"


def unique_download_file_name(directory, file_name, exists=None):
    """在同名文件已存在时生成 Chrome 风格的“文件名 (1).ext”。"""
    exists = exists or os.path.exists
    file_name = sanitize_download_file_name(file_name)
    candidate = file_name
    stem, suffix = os.path.splitext(file_name)
    number = 1
    while exists(os.path.join(directory, candidate)):
        candidate = "{} ({}){}".format(stem, number, suffix)
        number += 1
        if number > 9_999:
            raise OSError("无法生成不重复的下载文件名。")
    return candidate


def _download_directory(settings_provider):
    """按当前对话权限返回下载目录，错误时返回空目录和原因。"""
    settings = {}
    if callable(settings_provider):
        try:
            values = settings_provider()
            if isinstance(values, dict):
                settings = values
        except Exception:
            settings = {}
    scope = permission_scope(settings) if callable(settings_provider) else (
        PERMISSION_SCOPE_FULL)
    if scope == PERMISSION_SCOPE_FULL:
        directory = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DownloadLocation)
        if not directory:
            return "", "无法确定下载文件夹。"
    else:
        try:
            workspace = normalize_workspace_root(
                settings.get("ai_agent_workspace"))
        except (OSError, ValueError):
            workspace = ""
        if not workspace:
            return "", "请先在当前对话下方选择项目文件夹，再下载文件。"
        try:
            directory = str(resolve_workspace_path(
                workspace, "下载", permission_scope=scope))
        except AgentRuntimeError as exc:
            return "", str(exc)
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError:
        return "", "无法创建下载文件夹。"
    return directory, ""


def _format_download_bytes(value):
    value = max(0, int(value or 0))
    units = ("B", "KB", "MB", "GB", "TB")
    amount = float(value)
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return (
                "{:.0f} {}".format(amount, unit)
                if unit == "B" else "{:.1f} {}".format(amount, unit)
            )
        amount /= 1024
    return "{} B".format(value)


def _download_state_value(value):
    """兼容 PySide6 枚举与直接整数状态。"""
    if hasattr(value, "value"):
        value = value.value
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


@dataclass
class _BrowserDownload:
    download_id: str
    request: object
    file_name: str
    source_url: str
    directory: str
    ai_triggered: bool = False
    received_bytes: int = 0
    total_bytes: int = 0
    state: int = 0
    message: str = "等待下载"
    finished: bool = False
    finished_ok: bool = False

    @property
    def save_path(self):
        return os.path.join(self.directory, self.file_name)

    def info(self):
        return {
            "download_id": self.download_id,
            "file_name": self.file_name,
            "source_url": self.source_url,
            "save_path": self.save_path,
            "directory": self.directory,
            "received_bytes": int(self.received_bytes),
            "total_bytes": int(self.total_bytes),
            "state": int(self.state),
            "message": self.message,
            "completed": bool(self.finished_ok),
            "finished": bool(self.finished),
            "ai_triggered": bool(self.ai_triggered),
        }


class BrowserDownloadsDialog(QDialog):
    """浏览器会话内的 Chrome 风格下载列表。"""

    def __init__(self, browser_window):
        super().__init__(browser_window)
        self._browser_window = browser_window
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(120)
        self._refresh_timer.timeout.connect(self.refresh)
        self.setObjectName("browserDownloadsDialog")
        self.setWindowTitle("下载内容")
        self.setModal(False)
        self.resize(760, 500)
        self.setMinimumSize(620, 360)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)
        header = QHBoxLayout()
        title = QLabel("下载内容")
        title.setObjectName("browserDownloadsTitle")
        header.addWidget(title)
        header.addStretch(1)
        close_button = QPushButton("关闭")
        close_button.setObjectName("browserDownloadAction")
        close_button.clicked.connect(self.close)
        header.addWidget(close_button)
        root.addLayout(header)

        self._scroll = QScrollArea()
        self._scroll.setObjectName("browserDownloadsScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content.setObjectName("browserDownloadsContent")
        self._list_layout = QVBoxLayout(content)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(8)
        self._scroll.setWidget(content)
        root.addWidget(self._scroll, 1)
        browser_window.download_changed.connect(self._schedule_refresh)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def _schedule_refresh(self, _download_id=""):
        if self.isVisible() and not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def refresh(self):
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        records = self._browser_window.download_records()
        if not records:
            empty = QLabel("还没有下载记录。点击网页中的下载链接后，文件会显示在这里。")
            empty.setObjectName("browserDownloadsEmpty")
            empty.setWordWrap(True)
            self._list_layout.addWidget(empty)
        else:
            for record in records:
                self._list_layout.addWidget(
                    self._build_download_row(record.info()))
        self._list_layout.addStretch(1)

    def _build_download_row(self, info):
        row = QFrame()
        row.setObjectName("browserDownloadRow")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(12)

        icon_label = QLabel()
        icon_label.setObjectName("browserDownloadIcon")
        icon = QFileIconProvider().icon(QFileInfo(info["save_path"]))
        icon_label.setPixmap(icon.pixmap(QSize(32, 32)))
        icon_label.setFixedSize(36, 36)
        layout.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignTop)

        details = QVBoxLayout()
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(3)
        name = QLabel(info["file_name"])
        name.setObjectName("browserDownloadName")
        name.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        details.addWidget(name)
        status_text = info["message"]
        if (
            not info["finished"]
            and info["total_bytes"] > 0
        ):
            status_text += " · {} / {}".format(
                _format_download_bytes(info["received_bytes"]),
                _format_download_bytes(info["total_bytes"]),
            )
        status = QLabel(status_text)
        status.setObjectName(
            "browserDownloadError"
            if info["finished"] and not info["completed"]
            else "browserDownloadStatus")
        status.setWordWrap(True)
        details.addWidget(status)
        source = QLabel(info["source_url"] or "来源地址不可用")
        source.setObjectName("browserDownloadMeta")
        source.setWordWrap(True)
        source.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        details.addWidget(source)
        path = QLabel(info["save_path"])
        path.setObjectName("browserDownloadMeta")
        path.setWordWrap(True)
        path.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        details.addWidget(path)
        layout.addLayout(details, 1)

        actions = QVBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        open_button = QPushButton("打开")
        open_button.setObjectName("browserDownloadPrimary")
        open_button.setEnabled(bool(info["completed"]))
        open_button.clicked.connect(
            lambda _checked=False, did=info["download_id"]:
            self._browser_window.open_download(did))
        actions.addWidget(open_button)
        folder_button = QPushButton("所在文件夹")
        folder_button.setObjectName("browserDownloadAction")
        folder_button.clicked.connect(
            lambda _checked=False, did=info["download_id"]:
            self._browser_window.reveal_download(did))
        actions.addWidget(folder_button)
        copy_button = QPushButton("复制地址")
        copy_button.setObjectName("browserDownloadAction")
        copy_button.setEnabled(bool(info["source_url"]))
        copy_button.clicked.connect(
            lambda _checked=False, did=info["download_id"]:
            self._browser_window.copy_download_url(did))
        actions.addWidget(copy_button)
        if not info["finished"]:
            pause_button = QPushButton(
                "继续" if self._browser_window.download_is_paused(
                    info["download_id"]) else "暂停")
            pause_button.setObjectName("browserDownloadAction")
            was_paused = pause_button.text() == "继续"
            pause_button.clicked.connect(
                lambda _checked=False, did=info["download_id"],
                paused=was_paused:
                self._browser_window.set_download_paused(did, not paused))
            actions.addWidget(pause_button)
            cancel_button = QPushButton("取消")
            cancel_button.setObjectName("browserDownloadAction")
            cancel_button.clicked.connect(
                lambda _checked=False, did=info["download_id"]:
                self._browser_window.cancel_download(did))
            actions.addWidget(cancel_button)
        else:
            remove_button = QPushButton("移除")
            remove_button.setObjectName("browserDownloadAction")
            remove_button.clicked.connect(
                lambda _checked=False, did=info["download_id"]:
                self._browser_window.remove_download(did))
            actions.addWidget(remove_button)
        layout.addLayout(actions)
        return row


def normalize_browser_address(value):
    """规范化用户手动输入的网页地址，允许本机开发地址。"""
    text = str(value or "").strip()
    if not text:
        raise BrowserUrlError("请输入网址。")
    if len(text) > 2048:
        raise BrowserUrlError("网址过长。")
    if any(ord(char) < 32 or char.isspace() for char in text):
        raise BrowserUrlError("网址不能包含空白或控制字符。")
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise BrowserUrlError("网址格式无效。") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise BrowserUrlError("只允许 HTTP 或 HTTPS 网址。")
    if parts.username is not None or parts.password is not None:
        raise BrowserUrlError("网址不能包含用户名或密码。")
    host = str(parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise BrowserUrlError("网址缺少域名。")
    netloc = host
    if ":" in host and not host.startswith("["):
        netloc = "[{}]".format(host)
    if port is not None:
        netloc += ":{}".format(port)
    return urlunsplit((
        scheme, netloc, parts.path or "/", parts.query, parts.fragment,
    ))


def _host_is_private(host):
    host = str(host or "").lower().rstrip(".")
    if (
        host == "localhost"
        or host.endswith(_LOCAL_NAME_SUFFIXES)
    ):
        return True
    candidate = host.strip("[]")
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        try:
            candidate = socket.inet_ntoa(socket.inet_aton(candidate))
            address = ipaddress.ip_address(candidate)
        except (OSError, ValueError):
            return False
    return not is_public_ip_address(str(address))


def _browser_icon(filename):
    return QIcon(os.path.join(_find_assets_dir(), filename))


@dataclass
class _BrowserTab:
    tab_id: str
    page: QWebEnginePage
    view: QWebEngineView
    title: str = "新标签页"
    progress: int = 0
    element_signatures: dict[str, dict[str, str]] = field(
        default_factory=dict)


class _RequestInterceptor(QWebEngineUrlRequestInterceptor):
    def __init__(self, owner):
        super().__init__(owner)
        self._owner = owner

    def interceptRequest(self, info):
        url = info.requestUrl()
        scheme = url.scheme().lower()
        # data/blob 资源由当前网页自身生成，不能借此导航到外部协议；
        # 顶层导航仍由 _AgentWebPage.acceptNavigationRequest() 限制为 HTTP(S)。
        if not is_allowed_resource_scheme(scheme):
            info.block(True)
            return
        if not self._owner.private_access_allowed:
            if _host_is_private(url.host()):
                info.block(True)


class _AgentWebPage(QWebEnginePage):
    def __init__(self, profile, parent=None):
        super().__init__(profile, parent)
        self._popup_page_factory = None
        self._upload_paths = []
        self._upload_consumed = False

    def _report_status(self, text):
        owner = self.parent()
        if owner is not None and hasattr(owner, "set_status"):
            owner.set_status(text)

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        if url.scheme().lower() not in ("http", "https"):
            return False
        return super().acceptNavigationRequest(
            url, navigation_type, is_main_frame)

    def createWindow(self, window_type):
        factory = self._popup_page_factory
        if callable(factory):
            try:
                page = factory(self)
            except Exception:
                page = None
            if isinstance(page, QWebEnginePage):
                return page
        # 无法创建受控标签页时回退到当前页，避免出现未纳管的新窗口。
        return self

    def javaScriptAlert(self, security_origin, message):
        self._report_status("网页尝试弹出提示，已阻止：{}".format(
            str(message or "")[:160]))

    def javaScriptConfirm(self, security_origin, message):
        self.javaScriptAlert(security_origin, message)
        return False

    def javaScriptPrompt(
            self, security_origin, message, default_value):
        self.javaScriptAlert(security_origin, message)
        return False, ""

    def chooseFiles(self, mode, old_files, accepted_mime_types):
        paths = [
            path for path in self._upload_paths
            if os.path.isfile(path)
        ]
        self._upload_paths = []
        self._upload_consumed = bool(paths)
        if paths:
            self._report_status(
                "正在上传文件：{} 个".format(len(paths)))
            return paths
        self._report_status("网页选择文件请求没有对应的上传任务。")
        return []


class AgentBrowserWindow(QMainWindow):
    load_finished = Signal(bool)
    render_process_failed = Signal(str)
    active_tab_changed = Signal(str)
    active_tab_load_started = Signal()
    popup_tab_created = Signal(str, str)
    download_started = Signal(str, object)
    download_changed = Signal(str)
    download_finished = Signal(str, bool, object)

    def __init__(self, parent=None, persist_session=False):
        super().__init__(parent)
        self.setObjectName("agentBrowserWindow")
        self.setStyleSheet(AGENT_BROWSER_STYLE)
        self._closing_allowed = False
        self.private_access_allowed = False
        self._tabs = {}
        self._active_tab_id = ""
        self._next_tab_id = 1
        self._downloads = {}
        self._next_download_id = 1
        self._downloads_dialog = None
        self._download_trigger_ai = False
        self._settings_provider = None
        self.setWindowTitle("安小护浏览器")
        self.resize(1120, 760)
        self.setMinimumSize(760, 520)

        root = QWidget()
        root.setObjectName("agentBrowserRoot")
        root_lo = QVBoxLayout(root)
        root_lo.setContentsMargins(0, 0, 0, 0)
        root_lo.setSpacing(0)

        tab_strip = QWidget()
        tab_strip.setObjectName("browserTabStrip")
        tab_strip_lo = QHBoxLayout(tab_strip)
        tab_strip_lo.setContentsMargins(8, 6, 8, 0)
        tab_strip_lo.setSpacing(0)

        self.tab_bar = QTabBar()
        self.tab_bar.setObjectName("browserTabs")
        self.tab_bar.setExpanding(False)
        self.tab_bar.setMovable(True)
        self.tab_bar.setElideMode(Qt.TextElideMode.ElideRight)
        self.tab_bar.setDocumentMode(True)
        self.tab_bar.setDrawBase(False)
        self.tab_bar.setUsesScrollButtons(True)
        self.tab_bar.setIconSize(QSize(16, 16))
        self.tab_bar.setMinimumWidth(0)
        self.tab_bar.setAccessibleName("网页标签页")
        self.new_tab_button = QToolButton()
        self.new_tab_button.setObjectName("browserNewTab")
        self.new_tab_button.setToolTip("新建标签页")
        self.new_tab_button.setAccessibleName("新建标签页")
        self.new_tab_button.setIcon(_browser_icon("browser_new_tab.svg"))
        self.new_tab_button.setIconSize(QSize(16, 16))
        tab_strip_lo.addWidget(self.tab_bar)
        tab_strip_lo.addWidget(self.new_tab_button)
        tab_strip_lo.addStretch(1)
        root_lo.addWidget(tab_strip)

        toolbar_widget = QWidget()
        toolbar_widget.setObjectName("browserToolbar")
        toolbar = QHBoxLayout(toolbar_widget)
        toolbar.setContentsMargins(8, 4, 10, 6)
        toolbar.setSpacing(4)
        self.back_button = QToolButton()
        self.back_button.setObjectName("browserNavButton")
        self.back_button.setToolTip("后退")
        self.back_button.setIcon(_browser_icon("http_previous.svg"))
        self.back_button.setIconSize(QSize(18, 18))
        self.forward_button = QToolButton()
        self.forward_button.setObjectName("browserNavButton")
        self.forward_button.setToolTip("前进")
        self.forward_button.setIcon(_browser_icon("http_next.svg"))
        self.forward_button.setIconSize(QSize(18, 18))
        self.reload_button = QToolButton()
        self.reload_button.setObjectName("browserNavButton")
        self.reload_button.setToolTip("刷新当前页面")
        self.reload_button.setIcon(_browser_icon("browser_reload.svg"))
        self.reload_button.setIconSize(QSize(18, 18))
        self.omnibox = QWidget()
        self.omnibox.setObjectName("browserOmnibox")
        self.omnibox.setMinimumHeight(36)
        omnibox_lo = QHBoxLayout(self.omnibox)
        omnibox_lo.setContentsMargins(10, 0, 4, 0)
        omnibox_lo.setSpacing(5)
        self.omnibox_icon = QLabel()
        self.omnibox_icon.setObjectName("browserOmniboxIcon")
        self.omnibox_icon.setFixedSize(18, 18)
        self.omnibox_icon.setPixmap(
            _browser_icon("browser_globe.svg").pixmap(QSize(16, 16)))
        self.address = QLineEdit()
        self.address.setObjectName("browserAddress")
        self.address.setPlaceholderText(
            "输入网址")
        self.address.setClearButtonEnabled(True)
        self.go_button = QToolButton()
        self.go_button.setObjectName("browserGoButton")
        self.go_button.setToolTip("打开网址")
        self.go_button.setIcon(_browser_icon("browser_go.svg"))
        self.go_button.setIconSize(QSize(17, 17))
        omnibox_lo.addWidget(self.omnibox_icon)
        omnibox_lo.addWidget(self.address, 1)
        omnibox_lo.addWidget(self.go_button)
        toolbar.addWidget(self.back_button)
        toolbar.addWidget(self.forward_button)
        toolbar.addWidget(self.reload_button)
        toolbar.addSpacing(4)
        toolbar.addWidget(self.omnibox, 1)
        self.download_button = QToolButton()
        self.download_button.setObjectName("browserNavButton")
        self.download_button.setToolTip("下载内容 (Ctrl+J)")
        self.download_button.setAccessibleName("下载内容")
        self.download_button.setIcon(
            _browser_icon("browser_download.svg"))
        self.download_button.setIconSize(QSize(18, 18))
        toolbar.addWidget(self.download_button)
        root_lo.addWidget(toolbar_widget)

        self.progress = QProgressBar()
        self.progress.setObjectName("browserProgress")
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 100)
        self.progress.hide()
        root_lo.addWidget(self.progress)

        if persist_session:
            self.profile = QWebEngineProfile(
                "AnhuToolboxAgentBrowser", self)
            self.profile.setHttpCacheType(
                QWebEngineProfile.HttpCacheType.DiskHttpCache)
            self.profile.setPersistentCookiesPolicy(
                QWebEngineProfile.PersistentCookiesPolicy
                .ForcePersistentCookies)
        else:
            self.profile = QWebEngineProfile(self)
            self.profile.setHttpCacheType(
                QWebEngineProfile.HttpCacheType.MemoryHttpCache)
            self.profile.setPersistentCookiesPolicy(
                QWebEngineProfile.PersistentCookiesPolicy
                .NoPersistentCookies)
        self.profile.downloadRequested.connect(self._on_download_requested)
        self.interceptor = _RequestInterceptor(self)
        self.profile.setUrlRequestInterceptor(self.interceptor)

        self.tab_views = QStackedWidget()
        self.tab_views.setObjectName("browserViews")
        root_lo.addWidget(self.tab_views, 1)
        self.status_label = QLabel()
        self.status_label.setObjectName("browserStatus")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        root_lo.addWidget(self.status_label)
        self.setCentralWidget(root)

        self._progress_timer = QTimer(self)
        self._progress_timer.setSingleShot(True)
        self._progress_timer.setInterval(350)
        self._progress_timer.timeout.connect(self.progress.hide)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(lambda: self.set_status(""))
        self._download_trigger_timer = QTimer(self)
        self._download_trigger_timer.setSingleShot(True)
        self._download_trigger_timer.setInterval(_DOWNLOAD_TRIGGER_MS)
        self._download_trigger_timer.timeout.connect(
            self._clear_download_trigger)

        self.address.installEventFilter(self)
        self.tab_bar.currentChanged.connect(
            self._on_tab_bar_current_changed)
        self.new_tab_button.clicked.connect(
            lambda _checked=False: self.open_new_tab())
        self.back_button.clicked.connect(self._go_back)
        self.forward_button.clicked.connect(self._go_forward)
        self.reload_button.clicked.connect(self._reload)
        self.go_button.clicked.connect(self._open_address)
        self.address.returnPressed.connect(self._open_address)
        self.download_button.clicked.connect(
            lambda _checked=False: self.show_downloads())
        self._downloads_shortcut = QShortcut(
            QKeySequence("Ctrl+J"), self)
        self._downloads_shortcut.activated.connect(self.show_downloads)
        self._create_tab(activate=True)

    @property
    def page(self):
        tab = self._active_tab()
        return tab.page if tab is not None else None

    @property
    def view(self):
        tab = self._active_tab()
        return tab.view if tab is not None else None

    def _active_tab(self):
        return self._tabs.get(self._active_tab_id)

    def active_tab_id(self):
        return self._active_tab_id

    def tab_count(self):
        return len(self._tabs)

    def _tab_index(self, tab_id):
        for index in range(self.tab_bar.count()):
            if self.tab_bar.tabData(index) == tab_id:
                return index
        return -1

    def _configure_page(self, page, tab_id):
        page.browser_tab_id = tab_id
        settings = page.settings()
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        # Chromium 只有允许 window.open 时才会调用 createWindow()；
        # createWindow() 会把网页请求强制转换为受控标签页。
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows,
            True)
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard,
            False)
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls,
            False)
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls,
            False)
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.PluginsEnabled, False)
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.PdfViewerEnabled, False)
        page.featurePermissionRequested.connect(
            lambda origin, feature, target=page:
            self._deny_legacy_permission(target, origin, feature))
        if hasattr(page, "permissionRequested"):
            page.permissionRequested.connect(self._deny_permission)
        page.fileSystemAccessRequested.connect(
            self._deny_file_system_access)
        page.renderProcessTerminated.connect(
            lambda status, code, tid=tab_id:
            self._on_render_process_terminated(tid, status, code))
        page.urlChanged.connect(
            lambda url, tid=tab_id: self._on_url_changed(tid, url))
        page.titleChanged.connect(
            lambda title, tid=tab_id: self._on_title_changed(tid, title))
        page.iconChanged.connect(
            lambda icon, tid=tab_id: self._on_icon_changed(tid, icon))
        page.loadStarted.connect(
            lambda tid=tab_id: self._on_load_started(tid))
        page.loadProgress.connect(
            lambda value, tid=tab_id:
            self._on_load_progress(tid, value))
        page.loadFinished.connect(
            lambda ok, tid=tab_id: self._on_load_finished(tid, ok))

    def _create_popup_page(self, source_page):
        if len(self._tabs) >= _MAX_TABS:
            self.set_status("最多同时打开 12 个标签页。")
            return None
        source_id = getattr(source_page, "browser_tab_id", "")
        tab = self._create_tab(
            activate=True, popup_source_tab_id=source_id)
        return tab.page if tab is not None else None

    def _create_tab(self, activate=True, popup_source_tab_id=None):
        if len(self._tabs) >= _MAX_TABS:
            self.set_status("最多同时打开 12 个标签页。")
            return None
        tab_id = "tab-{}".format(self._next_tab_id)
        self._next_tab_id += 1
        page = _AgentWebPage(self.profile, self)
        page._popup_page_factory = self._create_popup_page
        self._configure_page(page, tab_id)
        view = QWebEngineView()
        view.setObjectName("browserView")
        view.setPage(page)
        view.installEventFilter(self)
        tab = _BrowserTab(
            tab_id=tab_id,
            page=page,
            view=view,
        )
        self._tabs[tab_id] = tab
        self.tab_views.addWidget(view)
        index = self.tab_bar.addTab(
            _browser_icon("browser_globe.svg"), tab.title)
        self.tab_bar.setTabData(index, tab_id)
        self.tab_bar.setTabToolTip(index, tab.title)
        close_button = self._create_tab_close_button(tab_id)
        self.tab_bar.setTabButton(
            index, QTabBar.ButtonPosition.RightSide, close_button)
        if popup_source_tab_id:
            self.popup_tab_created.emit(
                str(popup_source_tab_id), tab_id)
        if activate:
            self._activate_tab(tab_id)
        return tab

    def _create_tab_close_button(self, tab_id):
        button = QToolButton()
        button.setObjectName("browserTabClose")
        button.setIcon(_browser_icon("http_close.svg"))
        button.setIconSize(QSize(14, 14))
        button.setToolTip("关闭标签页")
        button.setAccessibleName("关闭标签页")
        button.setFixedSize(20, 20)
        button.setAutoRaise(True)
        button.clicked.connect(
            lambda _checked=False, tid=tab_id:
            self.close_tab(tid))
        return button

    def open_new_tab(self):
        tab = self._create_tab(activate=True)
        if tab is not None:
            self.address.clear()
            self.address.setFocus()
        return tab.tab_id if tab is not None else ""

    def new_tab(self, url=None, activate=True):
        tab = self._create_tab(activate=activate)
        if tab is None:
            return ""
        if url:
            tab.page.setUrl(QUrl(str(url)))
        return tab.tab_id

    def _on_tab_bar_current_changed(self, index):
        if index < 0:
            return
        tab_id = self.tab_bar.tabData(index)
        if tab_id:
            self._activate_tab(str(tab_id))

    def _activate_tab(self, tab_id):
        tab = self._tabs.get(tab_id)
        if tab is None:
            return
        previous = self._active_tab_id
        self._active_tab_id = tab_id
        index = self._tab_index(tab_id)
        if index >= 0 and self.tab_bar.currentIndex() != index:
            self.tab_bar.blockSignals(True)
            self.tab_bar.setCurrentIndex(index)
            self.tab_bar.blockSignals(False)
        self.tab_views.setCurrentWidget(tab.view)
        self._progress_timer.stop()
        self.progress.setValue(tab.progress)
        self.progress.setVisible(bool(tab.page.isLoading()))
        if tab.page.isLoading():
            self.set_status("正在加载…")
        else:
            self.set_status("")
        title = tab.title or "新标签页"
        self.setWindowTitle(
            "{} - 安小护浏览器".format(title)
            if title != "新标签页" else "安小护浏览器")
        self.address.setText(tab.page.url().toString())
        self._update_navigation_buttons()
        if previous != tab_id:
            self.active_tab_changed.emit(tab_id)

    def close_tab(self, tab_id=None):
        tab_id = str(tab_id or self._active_tab_id)
        tab = self._tabs.get(tab_id)
        if tab is None:
            return
        if len(self._tabs) <= 1:
            self.close()
            return
        index = self._tab_index(tab_id)
        if index < 0:
            return
        was_active = tab_id == self._active_tab_id
        self.tab_bar.blockSignals(True)
        self.tab_bar.removeTab(index)
        self.tab_bar.blockSignals(False)
        self.tab_views.removeWidget(tab.view)
        self._tabs.pop(tab_id, None)
        tab.view.deleteLater()
        tab.page.deleteLater()
        if was_active:
            next_index = min(index, self.tab_bar.count() - 1)
            next_id = self.tab_bar.tabData(next_index)
            if next_id:
                self._activate_tab(str(next_id))

    def set_status(self, text):
        text = str(text or "").strip()
        self._status_timer.stop()
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))

    def _set_status_temporarily(self, text, timeout=1400):
        self.set_status(text)
        if text:
            self._status_timer.start(timeout)

    def arm_ai_download(self, timeout_ms=_DOWNLOAD_TRIGGER_MS):
        """只放行本次 AI 点击附近由网页触发的下载。"""
        self._download_trigger_ai = True
        timeout_ms = max(250, int(timeout_ms))
        if self._download_trigger_timer.isActive():
            self._download_trigger_timer.stop()
        self._download_trigger_timer.start(timeout_ms)

    def _clear_download_trigger(self):
        self._download_trigger_ai = False

    def _download_record(self, download_id):
        return self._downloads.get(str(download_id))

    def download_records(self):
        return list(self._downloads.values())

    def show_downloads(self):
        if self._downloads_dialog is None:
            self._downloads_dialog = BrowserDownloadsDialog(self)
        self._downloads_dialog.refresh()
        self._downloads_dialog.show()
        self._downloads_dialog.raise_()
        self._downloads_dialog.activateWindow()

    def download_is_paused(self, download_id):
        record = self._download_record(download_id)
        if record is None:
            return False
        try:
            return bool(record.request.isPaused())
        except Exception:
            return False

    def open_download(self, download_id):
        record = self._download_record(download_id)
        if record is None or not record.finished_ok:
            return
        if not os.path.isfile(record.save_path):
            self.set_status("下载文件已不存在。")
            return
        if not QDesktopServices.openUrl(
                QUrl.fromLocalFile(record.save_path)):
            self.set_status("无法打开下载文件。")

    def reveal_download(self, download_id):
        record = self._download_record(download_id)
        if record is None:
            return
        target = (
            record.save_path
            if os.path.isfile(record.save_path)
            else record.directory)
        if not target or not reveal_path(target):
            self.set_status("无法打开下载文件夹。")

    def copy_download_url(self, download_id):
        record = self._download_record(download_id)
        if record is None or not record.source_url:
            return
        QApplication.clipboard().setText(record.source_url)
        self._set_status_temporarily("下载地址已复制")

    def set_download_paused(self, download_id, paused):
        record = self._download_record(download_id)
        if record is None or record.finished:
            return
        try:
            if paused:
                record.request.pause()
            else:
                record.request.resume()
        except Exception:
            self.set_status("无法更改下载状态。")
            return
        self.download_changed.emit(record.download_id)

    def cancel_download(self, download_id):
        record = self._download_record(download_id)
        if record is None or record.finished:
            return
        try:
            record.request.cancel()
        except Exception:
            pass
        self._finish_download(
            record, False, "下载已取消", force_emit=True)

    def remove_download(self, download_id):
        record = self._download_record(download_id)
        if record is None or not record.finished:
            return
        self._downloads.pop(record.download_id, None)
        self.download_changed.emit(record.download_id)

    def set_settings_provider(self, provider):
        self._settings_provider = provider

    def _on_download_requested(self, request):
        ai_triggered = bool(self._download_trigger_ai)
        self._clear_download_trigger()
        if not ai_triggered:
            try:
                request.cancel()
            except Exception:
                pass
            self.set_status("已阻止网页在空闲时自动下载。")
            return
        directory, error = _download_directory(self._settings_provider)
        if error:
            try:
                request.cancel()
            except Exception:
                pass
            self.set_status(error)
            return
        suggested = sanitize_download_file_name(
            getattr(request, "suggestedFileName", lambda: "")())
        reserved_paths = {
            record.save_path
            for record in self._downloads.values()
            if not record.finished
        }
        try:
            file_name = unique_download_file_name(
                directory,
                suggested,
                exists=lambda path: (
                    os.path.exists(path) or path in reserved_paths),
            )
            request.setDownloadDirectory(directory)
            request.setDownloadFileName(file_name)
        except Exception:
            try:
                request.cancel()
            except Exception:
                pass
            self.set_status("无法准备下载文件。")
            return
        try:
            source_url = request.url().toString()
        except Exception:
            source_url = self.current_url()
        download_id = "d{}".format(self._next_download_id)
        self._next_download_id += 1
        record = _BrowserDownload(
            download_id=download_id,
            request=request,
            file_name=file_name,
            source_url=source_url,
            directory=directory,
            ai_triggered=True,
            state=_download_state_value(
                QWebEngineDownloadRequest.DownloadState
                .DownloadRequested),
            message="正在连接…",
        )
        self._downloads[download_id] = record
        try:
            request.stateChanged.connect(
                lambda _state, did=download_id:
                self._on_download_state_changed(did))
            request.receivedBytesChanged.connect(
                lambda did=download_id:
                self._on_download_progress_changed(did))
            request.totalBytesChanged.connect(
                lambda did=download_id:
                self._on_download_progress_changed(did))
        except Exception:
            self._finish_download(
                record, False, "无法开始下载")
            return
        self.set_status("开始下载：{}".format(file_name))
        self.download_started.emit(download_id, record.info())
        self.download_changed.emit(download_id)
        try:
            request.accept()
        except Exception:
            self._finish_download(
                record, False, "无法开始下载")

    def _on_download_progress_changed(self, download_id):
        record = self._download_record(download_id)
        if record is None or record.finished:
            return
        try:
            record.received_bytes = int(
                record.request.receivedBytes())
            record.total_bytes = int(record.request.totalBytes())
        except Exception:
            pass
        record.message = "正在下载"
        if record.total_bytes > 0:
            percent = min(
                100,
                int(
                    record.received_bytes * 100
                    / record.total_bytes))
            record.message = "正在下载 {}%".format(percent)
        self.download_changed.emit(record.download_id)

    def _on_download_state_changed(self, download_id):
        record = self._download_record(download_id)
        if record is None or record.finished:
            return
        try:
            state = _download_state_value(record.request.state())
            record.received_bytes = int(
                record.request.receivedBytes())
            record.total_bytes = int(
                record.request.totalBytes())
        except Exception:
            return
        record.state = state
        states = QWebEngineDownloadRequest.DownloadState
        if state == _download_state_value(states.DownloadCompleted):
            self._finish_download(
                record, True, "下载完成")
        elif state == _download_state_value(states.DownloadCancelled):
            self._finish_download(
                record, False, "下载已取消")
        elif state == _download_state_value(states.DownloadInterrupted):
            detail = ""
            try:
                detail = str(
                    record.request.interruptReasonString() or "")
            except Exception:
                pass
            self._finish_download(
                record,
                False,
                "下载失败：{}".format(detail)
                if detail else "下载失败",
            )
        elif state == _download_state_value(states.DownloadInProgress):
            self._on_download_progress_changed(download_id)

    def _finish_download(
            self, record, ok, message, force_emit=False):
        if record.finished and not force_emit:
            return
        was_finished = record.finished
        record.finished = True
        record.finished_ok = bool(ok)
        record.message = str(message)
        self.set_status(record.message)
        self.download_changed.emit(record.download_id)
        if not was_finished or force_emit:
            self.download_finished.emit(
                record.download_id, bool(ok), record.info())

    def eventFilter(self, watched, event):
        if watched is self.address and event.type() in (
                QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.omnibox.setProperty(
                "focused", event.type() == QEvent.Type.FocusIn)
            self.omnibox.style().unpolish(self.omnibox)
            self.omnibox.style().polish(self.omnibox)
            self.omnibox.update()
        if (
            isinstance(watched, QWebEngineView)
            and (
                event.type() == QEvent.Type.MouseButtonPress
                or (
                    event.type() == QEvent.Type.KeyPress
                    and event.key() in (
                        Qt.Key.Key_Return,
                        Qt.Key.Key_Enter,
                        Qt.Key.Key_Space,
                    )
                )
            )
        ):
            self.arm_ai_download()
        return super().eventFilter(watched, event)

    def set_private_access(self, allowed):
        self.private_access_allowed = bool(allowed)

    def load_url(self, url, allow_private=False):
        self.private_access_allowed = bool(allow_private)
        self.page.setUrl(QUrl(str(url)))

    def current_url(self):
        return self.page.url().toString()

    def is_loading(self):
        return bool(self.page.isLoading())

    def snapshot(self, callback):
        tab = self._active_tab()
        if tab is None:
            callback({"ok": False, "error": "浏览器还没有活动标签页。"})
            return
        script = r"""
        (() => {
          try {
          const clean = (value, limit) =>
            String(value || '').replace(/\s+/g, ' ').trim().slice(0, limit);
          const visible = (el) => {
            if (!el || !el.isConnected) return false;
            const view = el.ownerDocument && el.ownerDocument.defaultView;
            const style = (view || window).getComputedStyle(el);
            const rect = el.getBoundingClientRect();
            return style.display !== 'none'
              && style.visibility !== 'hidden'
              && Number(style.opacity || 1) !== 0
              && rect.width > 0 && rect.height > 0;
          };
          const roots = [];
          const seenRoots = new Set();
          const registerRoot = (root) => {
            if (!root || seenRoots.has(root)) return;
            seenRoots.add(root);
            roots.push(root);
            let nodes = [];
            try {
              nodes = Array.from(root.querySelectorAll('*'));
            } catch (_error) {
              return;
            }
            for (const node of nodes) {
              if (node.shadowRoot) registerRoot(node.shadowRoot);
              if (String(node.tagName || '').toLowerCase() === 'iframe') {
                try {
                  if (node.contentDocument)
                    registerRoot(node.contentDocument);
                } catch (_error) {}
              }
            }
          };
          registerRoot(document);
          const candidates = [];
          const seenElements = new Set();
          for (const root of roots) {
            let nodes = [];
            try {
              nodes = root.querySelectorAll(
                'a[href],button,input,textarea,select,iframe,' +
                '[role="button"],[contenteditable="true"]');
            } catch (_error) {}
            for (const el of nodes) {
              if (!seenElements.has(el)) {
                seenElements.add(el);
                candidates.push(el);
              }
            }
          }
          window.__anhuAgentElements = [];
          const elements = [];
          for (const el of candidates) {
            if (elements.length >= 80) break;
            if (!visible(el)) continue;
            const ref = 'e' + (elements.length + 1);
            window.__anhuAgentElements.push(el);
            const tag = String(el.tagName || '').toLowerCase();
            const role = clean(
              el.getAttribute('role') || tag || 'element', 32);
            let label = el.innerText
              || el.getAttribute('aria-label')
              || el.getAttribute('placeholder')
              || el.getAttribute('title')
              || el.getAttribute('name')
              || '';
            if (tag === 'input' || tag === 'textarea') {
              const type = String(el.type || 'text').toLowerCase();
              if (type === 'password') {
                label = label || '密码输入框';
              }
            }
            elements.push({
              ref,
              role,
              label: clean(label, 240) || '(无标签)',
              type: tag === 'input'
                ? clean(el.type || 'text', 32).toLowerCase()
                : '',
              disabled: !!el.disabled,
              href: tag === 'a' ? clean(el.href, 500) : ''
            });
          }
          const textParts = [];
          if (document.body && document.body.innerText)
            textParts.push(document.body.innerText);
          for (const root of roots.slice(1)) {
            if (root.body && root.body.innerText)
              textParts.push(root.body.innerText);
            else if (root.host)
              textParts.push(root.textContent || '');
          }
          const text = clean(
            textParts.join('\n'),
            12000);
          return JSON.stringify({
            ok: true,
            title: clean(document.title, 300),
            url: clean(location.href, 2048),
            text,
            elements
          });
          } catch (error) {
            return JSON.stringify({
              ok: false,
              error: String(error && error.message || error)
            });
          }
        })()
        """
        def receive(result):
            tab.element_signatures = self._snapshot_signatures(result)
            callback(result)

        tab.page.runJavaScript(
            script, self._json_callback(receive))

    @staticmethod
    def _snapshot_signatures(result):
        signatures = {}
        if isinstance(result, dict) and result.get("ok"):
            for item in result.get("elements") or []:
                if not isinstance(item, dict):
                    continue
                try:
                    ref = normalize_element_ref(item.get("ref"))
                except BrowserPolicyError:
                    continue
                signatures[ref] = {
                    "role": str(item.get("role") or "")[:32],
                    "label": str(item.get("label") or "")[:240],
                    "type": str(item.get("type") or "")[:32],
                    "href": str(item.get("href") or "")[:500],
                }
        return signatures

    def click_ref(self, ref, callback):
        tab = self._active_tab()
        if tab is None:
            callback({"ok": False, "error": "浏览器还没有活动标签页。"})
            return
        try:
            ref = normalize_element_ref(ref)
        except BrowserPolicyError as exc:
            callback({"ok": False, "error": str(exc)})
            return
        expected = tab.element_signatures.get(ref)
        if expected is None:
            callback({
                "ok": False,
                "error": "网页元素快照已失效，请重新读取页面。",
            })
            return
        ref_json = json.dumps(ref)
        expected_json = json.dumps(expected)
        script = """
        (() => {
          const clean = (value, limit) =>
            String(value || '').replace(/\\s+/g, ' ').trim().slice(0, limit);
          const index = parseInt(String(%s || '').slice(1), 10) - 1;
          const el = (window.__anhuAgentElements || [])[index];
          if (!el) return JSON.stringify({ok: false, error: '网页元素已失效，请重新读取页面。'});
          if (el.disabled) return JSON.stringify({ok: false, error: '网页元素当前不可用。'});
          if ((el.getAttribute('aria-disabled') || '').toLowerCase() === 'true')
            return JSON.stringify({ok: false, error: '网页元素当前不可用。'});
          const tag = String(el.tagName || '').toLowerCase();
          const role = clean(el.getAttribute('role') || tag || 'element', 32);
          let label = el.innerText
            || el.getAttribute('aria-label')
            || el.getAttribute('placeholder')
            || el.getAttribute('title')
            || el.getAttribute('name')
            || '';
          const type = tag === 'input'
            ? clean(el.type || 'text', 32).toLowerCase()
            : '';
          if ((tag === 'input' || tag === 'textarea') && type === 'password')
            label = label || '密码输入框';
          const actual = {
            role,
            label: clean(label, 240) || '(无标签)',
            type,
            href: tag === 'a' ? clean(el.href, 500) : ''
          };
          const expected = %s;
          if (Object.keys(expected).some(key => actual[key] !== expected[key]))
            return JSON.stringify({ok: false, error: '网页元素已变化，请重新读取页面并确认。'});
          el.scrollIntoView({block: 'center', inline: 'center'});
          if (typeof el.focus === 'function') el.focus();
          el.click();
          return JSON.stringify({ok: true});
        })()
        """ % (ref_json, expected_json)
        tab.page.runJavaScript(
            script, self._json_callback(callback))

    def fill_ref(self, ref, text, callback):
        tab = self._active_tab()
        if tab is None:
            callback({"ok": False, "error": "浏览器还没有活动标签页。"})
            return
        try:
            ref = normalize_element_ref(ref)
            text = normalize_fill_text(text)
        except BrowserPolicyError as exc:
            callback({"ok": False, "error": str(exc)})
            return
        expected = tab.element_signatures.get(ref)
        if expected is None:
            callback({
                "ok": False,
                "error": "网页元素快照已失效，请重新读取页面。",
            })
            return
        ref_json = json.dumps(ref)
        text_json = json.dumps(text)
        expected_json = json.dumps(expected)
        script = """
        (() => {
          const clean = (value, limit) =>
            String(value || '').replace(/\\s+/g, ' ').trim().slice(0, limit);
          const index = parseInt(String(%s || '').slice(1), 10) - 1;
          const el = (window.__anhuAgentElements || [])[index];
          if (!el) return JSON.stringify({ok: false, error: '网页元素已失效，请重新读取页面。'});
          if (el.disabled) return JSON.stringify({ok: false, error: '网页元素当前不可用。'});
          if ((el.getAttribute('aria-disabled') || '').toLowerCase() === 'true')
            return JSON.stringify({ok: false, error: '网页元素当前不可用。'});
          const tag = String(el.tagName || '').toLowerCase();
          const role = clean(el.getAttribute('role') || tag || 'element', 32);
          let label = el.innerText
            || el.getAttribute('aria-label')
            || el.getAttribute('placeholder')
            || el.getAttribute('title')
            || el.getAttribute('name')
            || '';
          const inputType = tag === 'input'
            ? clean(el.type || 'text', 32).toLowerCase()
            : '';
          if ((tag === 'input' || tag === 'textarea') && inputType === 'password')
            label = label || '密码输入框';
          const actual = {
            role,
            label: clean(label, 240) || '(无标签)',
            type: inputType,
            href: tag === 'a' ? clean(el.href, 500) : ''
          };
          const expected = %s;
          if (Object.keys(expected).some(key => actual[key] !== expected[key]))
            return JSON.stringify({ok: false, error: '网页元素已变化，请重新读取页面并确认。'});
          if (!(el instanceof HTMLInputElement
                || el instanceof HTMLTextAreaElement
                || el.isContentEditable))
            return JSON.stringify({ok: false, error: '该元素不是可填写的输入框。'});
          if (el instanceof HTMLInputElement) {
            const type = String(el.type || 'text').toLowerCase();
            if (['checkbox', 'radio', 'file', 'button', 'submit',
                 'reset', 'image', 'hidden'].includes(type))
              return JSON.stringify({ok: false, error: '该输入框类型不支持填写。'});
            if (type === 'password')
              return JSON.stringify({
                ok: false,
                error: '出于安全考虑，安小护不能填写密码框，请手动输入。'
              });
          }
          const value = %s;
          el.scrollIntoView({block: 'center', inline: 'center'});
          if (typeof el.focus === 'function') el.focus();
          if (el.isContentEditable) {
            el.textContent = value;
          } else {
            const proto = el instanceof HTMLTextAreaElement
              ? HTMLTextAreaElement.prototype
              : HTMLInputElement.prototype;
            const descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
            if (descriptor && descriptor.set) descriptor.set.call(el, value);
            else el.value = value;
          }
          el.dispatchEvent(new Event('input', {bubbles: true}));
          el.dispatchEvent(new Event('change', {bubbles: true}));
          return JSON.stringify({ok: true});
        })()
        """ % (ref_json, expected_json, text_json)
        tab.page.runJavaScript(
            script, self._json_callback(callback))

    def arm_upload(self, paths):
        tab = self._active_tab()
        if tab is None:
            return False
        values = [
            os.path.abspath(str(path))
            for path in (paths or [])
            if os.path.isfile(str(path))
        ]
        tab.page._upload_paths = values
        tab.page._upload_consumed = False
        return bool(values)

    def upload_ref(self, ref, callback):
        tab = self._active_tab()
        if tab is None:
            callback({"ok": False, "error": "浏览器还没有活动标签页。"})
            return
        try:
            ref = normalize_element_ref(ref)
        except BrowserPolicyError as exc:
            callback({"ok": False, "error": str(exc)})
            return
        expected = tab.element_signatures.get(ref)
        if expected is None:
            callback({
                "ok": False,
                "error": "网页元素快照已失效，请重新读取页面。",
            })
            return
        paths = [
            path for path in tab.page._upload_paths
            if os.path.isfile(path)
        ]
        if not paths:
            callback({
                "ok": False,
                "error": "当前没有待上传的文件。",
            })
            return
        payload = []
        total_bytes = 0
        for path in paths:
            try:
                total_bytes += os.path.getsize(path)
            except OSError:
                callback({
                    "ok": False,
                    "error": "无法读取待上传文件：{}".format(
                        os.path.basename(path)),
                })
                return
            if total_bytes > _MAX_AGENT_UPLOAD_BYTES:
                callback({
                    "ok": False,
                    "error": "本次上传文件总大小超过 16 MB 限制。",
                })
                return
            try:
                with open(path, "rb") as stream:
                    encoded = base64.b64encode(
                        stream.read()).decode("ascii")
            except OSError:
                callback({
                    "ok": False,
                    "error": "无法读取待上传文件：{}".format(
                        os.path.basename(path)),
                })
                return
            mime, _encoding = mimetypes.guess_type(path)
            payload.append({
                "name": os.path.basename(path),
                "mime": mime or "application/octet-stream",
                "data": encoded,
            })
        tab.page._upload_paths = []
        ref_json = json.dumps(ref)
        expected_json = json.dumps(expected)
        payload_json = json.dumps(payload, ensure_ascii=True)
        script = """
        (() => {
          const clean = (value, limit) =>
            String(value || '').replace(/\\s+/g, ' ').trim().slice(0, limit);
          const index = parseInt(String(%s || '').slice(1), 10) - 1;
          const el = (window.__anhuAgentElements || [])[index];
          if (!el || !el.isConnected)
            return JSON.stringify({ok: false, error: '网页元素已失效，请重新读取页面。'});
          const tag = String(el.tagName || '').toLowerCase();
          const role = clean(el.getAttribute('role') || tag || 'element', 32);
          const label = clean(
            el.innerText || el.getAttribute('aria-label') ||
            el.getAttribute('title') || el.getAttribute('name') || '',
            240) || '(无标签)';
          const type = tag === 'input'
            ? clean(el.type || 'text', 32).toLowerCase() : '';
          const actual = {
            role,
            label,
            type,
            href: tag === 'a' ? clean(el.href, 500) : ''
          };
          const expected = %s;
          if (Object.keys(expected).some(key => actual[key] !== expected[key]))
            return JSON.stringify({ok: false, error: '网页元素已变化，请重新读取页面并确认。'});
          if (!(el instanceof HTMLInputElement) ||
              String(el.type || '').toLowerCase() !== 'file')
            return JSON.stringify({ok: false, error: '该元素不是文件上传框。'});
          if (el.disabled)
            return JSON.stringify({ok: false, error: '文件上传框当前不可用。'});
          const payload = %s;
          const transfer = new DataTransfer();
          for (const item of payload) {
            const binary = atob(item.data);
            const bytes = new Uint8Array(binary.length);
            for (let index = 0; index < binary.length; index += 1)
              bytes[index] = binary.charCodeAt(index);
            transfer.items.add(new File(
              [bytes], item.name,
              {type: item.mime || 'application/octet-stream'}
            ));
          }
          el.files = transfer.files;
          el.dispatchEvent(new Event('input', {bubbles: true}));
          el.dispatchEvent(new Event('change', {bubbles: true}));
          return JSON.stringify({ok: true, count: payload.length});
        })()
        """ % (ref_json, expected_json, payload_json)

        def injected(result):
            if isinstance(result, dict) and result.get("ok"):
                tab.page._upload_consumed = True
            callback(result)

        tab.page.runJavaScript(
            script, self._json_callback(injected))

    def screenshot(self):
        tab = self._active_tab()
        if tab is None:
            return {"ok": False, "error": "浏览器还没有活动标签页。"}
        descriptor, path = tempfile.mkstemp(
            prefix="anhu_browser_", suffix=".png")
        os.close(descriptor)
        try:
            image = tab.view.grab()
            if image.isNull() or not image.save(path, "PNG"):
                return {
                    "ok": False,
                    "error": "无法截取当前网页画面。",
                }
            return {
                "ok": True,
                "path": path,
                "width": int(image.width()),
                "height": int(image.height()),
                "size": int(os.path.getsize(path)),
                "title": str(tab.title or ""),
                "url": tab.page.url().toString(),
            }
        except OSError as exc:
            return {
                "ok": False,
                "error": "无法保存网页截图：{}".format(exc),
            }

    @staticmethod
    def _json_callback(callback):
        def received(result):
            if isinstance(result, str):
                try:
                    result = json.loads(result)
                except json.JSONDecodeError:
                    result = {
                        "ok": False,
                        "error": "网页操作返回格式无效。",
                    }
            callback(result)

        return received

    def _open_address(self):
        try:
            url = normalize_browser_address(self.address.text())
        except BrowserUrlError as exc:
            self.set_status(str(exc))
            self.address.setFocus()
            self.address.selectAll()
            return
        self.arm_ai_download()
        self.load_url(url, allow_private=True)
        self.view.setFocus()

    def _go_back(self):
        self.arm_ai_download()
        self.private_access_allowed = True
        self.page.triggerAction(
            QWebEnginePage.WebAction.Back)

    def _go_forward(self):
        self.arm_ai_download()
        self.private_access_allowed = True
        self.page.triggerAction(
            QWebEnginePage.WebAction.Forward)

    def _reload(self):
        self.arm_ai_download()
        self.page.triggerAction(
            QWebEnginePage.WebAction.Reload)

    def _on_url_changed(self, tab_id, url):
        if tab_id != self._active_tab_id:
            return
        text = url.toString()
        if not self.address.hasFocus():
            self.address.setText(text)
        self._update_navigation_buttons()

    def _on_title_changed(self, tab_id, title):
        tab = self._tabs.get(tab_id)
        if tab is None:
            return
        display_title = str(title or "").strip() or "新标签页"
        tab.title = display_title
        index = self._tab_index(tab_id)
        if index >= 0:
            self.tab_bar.setTabText(index, display_title)
            self.tab_bar.setTabToolTip(index, display_title)
        if tab_id == self._active_tab_id:
            self.setWindowTitle(
                "{} - 安小护浏览器".format(display_title)
                if title else "安小护浏览器")

    def _on_icon_changed(self, tab_id, icon):
        index = self._tab_index(tab_id)
        if index < 0:
            return
        if not icon.isNull():
            self.tab_bar.setTabIcon(index, icon)
        else:
            self.tab_bar.setTabIcon(
                index, _browser_icon("browser_globe.svg"))

    def _on_load_started(self, tab_id):
        tab = self._tabs.get(tab_id)
        if tab is None:
            return
        tab.element_signatures = {}
        tab.progress = 0
        if tab_id != self._active_tab_id:
            return
        self._progress_timer.stop()
        self.progress.setValue(0)
        self.progress.show()
        self.set_status("正在加载…")
        self._update_navigation_buttons()
        self.active_tab_load_started.emit()

    def _on_load_progress(self, tab_id, progress):
        tab = self._tabs.get(tab_id)
        if tab is None:
            return
        tab.progress = int(progress)
        if (
                tab_id == self._active_tab_id
                and self.progress.isVisible()):
            self.progress.setValue(int(progress))

    def _on_load_finished(self, tab_id, ok):
        tab = self._tabs.get(tab_id)
        if tab is None or tab_id != self._active_tab_id:
            return
        tab.progress = 100
        self.progress.setValue(100)
        self._progress_timer.start()
        if ok:
            self._set_status_temporarily("网页已加载", 900)
        else:
            self.set_status("网页加载失败。")
        self._update_navigation_buttons()
        self.load_finished.emit(bool(ok))

    def _update_navigation_buttons(self):
        history = self.page.history()
        self.back_button.setEnabled(history.canGoBack())
        self.forward_button.setEnabled(history.canGoForward())

    def _deny_legacy_permission(
            self, page, security_origin, feature):
        page.setFeaturePermission(
            security_origin,
            feature,
            QWebEnginePage.PermissionPolicy.PermissionDeniedByUser,
        )

    def _deny_permission(self, permission):
        try:
            permission.deny()
        except Exception:
            pass

    def _deny_file_system_access(self, request):
        try:
            request.reject()
        except Exception:
            pass
        self.set_status("已阻止网页访问本地文件系统。")

    def _on_render_process_terminated(
            self, tab_id, status, code):
        if tab_id != self._active_tab_id:
            return
        self.set_status(
            "网页渲染进程异常退出（{} / {}）。"
            "如果当前从受限 IDE 或沙箱环境启动，"
            "请从普通桌面重新启动百宝箱后重试。".format(
                status, code))
        self.render_process_failed.emit(self.status_label.text())

    def closeEvent(self, event):
        if self._closing_allowed:
            super().closeEvent(event)
            return
        event.ignore()
        self.hide()

    def allow_close(self):
        self._closing_allowed = True

    def prepare_shutdown(self):
        for record in list(self._downloads.values()):
            if not record.finished:
                try:
                    record.request.cancel()
                except Exception:
                    pass
        for tab in list(self._tabs.values()):
            try:
                tab.page.setUrl(QUrl("about:blank"))
            except Exception:
                pass


class BrowserController(QObject):
    """把异步 WebEngine 操作汇总为安小护动作结果。"""

    command_finished = Signal(str, bool, str, object)

    def __init__(self, parent=None, settings_provider=None):
        super().__init__(parent)
        self._window = None
        self._settings_provider = settings_provider
        self._pending = None
        self._snapshot_url = None
        self._network_manager = None
        self._next_direct_download_id = 1
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(_ACTION_TIMEOUT_MS)
        self._timer.timeout.connect(self._on_timeout)

    @property
    def window(self):
        return self._window

    def open_manual(self):
        window = self._ensure_window()
        window.show()
        window.raise_()
        window.activateWindow()
        window.address.setFocus()
        window.address.selectAll()

    def execute(self, name, arguments):
        if self._pending is not None:
            self.command_finished.emit(
                str(name), False, "浏览器正在执行其他操作，请稍后再试。", None)
            return
        arguments = arguments if isinstance(arguments, dict) else {}
        pending = {
            "name": str(name),
            "arguments": dict(arguments),
            "token": object(),
            "stage": "dns",
        }
        if name == "browser_download":
            pending["stage"] = "direct_dns"
            pending["direct_redirects"] = 0
            pending["direct_committed"] = False
            if callable(self._settings_provider):
                try:
                    values = self._settings_provider()
                    if isinstance(values, dict):
                        pending["execution_settings"] = dict(values)
                except Exception:
                    pending["execution_settings"] = {}
            pending["download_id"] = "direct-{}".format(
                self._next_direct_download_id)
            self._next_direct_download_id += 1
            self._pending = pending
            self._timer.start(_DIRECT_DOWNLOAD_TIMEOUT_MS)
            try:
                url = normalize_agent_url(arguments.get("url"))
            except BrowserPolicyError as exc:
                self._finish(False, str(exc))
                return
            pending["url"] = url
            pending["current_url"] = url
            self._check_public_host(
                url, pending,
                lambda: self._start_direct_request(url, pending))
            return
        window = self._ensure_window()
        if name == "browser_open" and arguments.get("visible") is True:
            window.show()
            window.raise_()
            window.activateWindow()
        tab_id_getter = getattr(window, "active_tab_id", None)
        pending["tab_id"] = (
            str(tab_id_getter())
            if callable(tab_id_getter) else "")
        self._pending = pending
        self._timer.start()
        if name in (
                "browser_click", "browser_fill", "browser_upload"):
            if (
                self._snapshot_url is None
                or not self._same_url(
                    window.current_url(), self._snapshot_url)
            ):
                self._finish(
                    False, "当前网页已变化，请先重新读取网页。")
                return
        if name == "browser_open":
            try:
                url = normalize_agent_url(arguments.get("url"))
            except BrowserPolicyError as exc:
                self._finish(False, str(exc))
                return
            pending["url"] = url
            self._check_public_host(
                url, pending,
                lambda: self._load_ai_url(url, pending))
            return
        if name == "browser_read":
            self._with_public_page(
                pending, lambda: self._capture_snapshot(pending))
            return
        if name == "browser_click":
            pending["stage"] = "clicking"
            self._with_public_page(
                pending,
                lambda: self._click(
                    pending, arguments.get("ref")))
            return
        if name == "browser_fill":
            pending["stage"] = "filling"
            self._with_public_page(
                pending,
                lambda: self._fill(
                    pending,
                    arguments.get("ref"),
                    arguments.get("text"),
                ))
            return
        if name == "browser_screenshot":
            pending["stage"] = "screenshot"
            self._with_public_page(
                pending, lambda: self._screenshot(pending))
            return
        if name == "browser_upload":
            pending["stage"] = "uploading"
            self._with_public_page(
                pending,
                lambda: self._upload(
                    pending,
                    arguments.get("ref"),
                    arguments.get("paths"),
                ))
            return
        self._finish(False, "不支持的浏览器操作。")

    def shutdown(self):
        self._timer.stop()
        pending = self._pending
        self._pending = None
        if pending is not None:
            self._release_direct_download(pending, remove_part=True)
        if self._window is not None:
            self._window.allow_close()
            try:
                prepare = getattr(
                    self._window, "prepare_shutdown", None)
                if callable(prepare):
                    prepare()
                else:
                    self._window.page.setUrl(QUrl("about:blank"))
            except Exception:
                pass
            self._window.close()
            self._window.deleteLater()
            self._window = None
        self._snapshot_url = None

    def cancel(self):
        if self._pending is not None:
            self._finish(False, "浏览器操作已停止。")

    def _ensure_window(self):
        if self._window is not None:
            return self._window
        # BrowserController 是 QObject，不能作为 QMainWindow 的 QWidget
        # parent。窗口由控制器持有并在 shutdown() 中显式释放。
        persist_session = False
        provider = self._settings_provider
        if callable(provider):
            try:
                values = provider()
                if isinstance(values, dict):
                    persist_session = bool(
                        values.get("browser_persist_session"))
            except Exception:
                persist_session = False
        window = AgentBrowserWindow(
            persist_session=persist_session)
        window.set_settings_provider(self._settings_provider)
        window.load_finished.connect(self._on_load_finished)
        window.active_tab_load_started.connect(self._on_load_started)
        window.active_tab_changed.connect(
            self._on_active_tab_changed)
        window.popup_tab_created.connect(
            self._on_popup_tab_created)
        window.render_process_failed.connect(
            self._on_render_failed)
        window.download_started.connect(
            self._on_download_started)
        window.download_finished.connect(
            self._on_download_finished)
        self._window = window
        return window

    def _on_load_started(self):
        self._snapshot_url = None

    def _on_popup_tab_created(self, source_tab_id, target_tab_id):
        pending = self._pending
        if (
                pending is not None
                and pending.get("name") == "browser_click"
                and str(pending.get("tab_id")) == str(source_tab_id)
                and not pending.get("popup_tab_id")):
            pending["popup_tab_id"] = str(target_tab_id)

    def _on_active_tab_changed(self, tab_id):
        self._snapshot_url = None
        pending = self._pending
        if pending is None:
            return
        target_id = str(pending.get("popup_tab_id") or "")
        if target_id and str(tab_id) == target_id:
            pending["tab_id"] = target_id
            return
        if str(tab_id) != str(pending.get("tab_id")):
            self._finish(
                False, "浏览器标签页已切换，请重新读取网页。")

    @staticmethod
    def _same_url(first, second):
        try:
            return (
                normalize_agent_url(first)
                == normalize_agent_url(second)
            )
        except BrowserPolicyError:
            return False

    def _current_pending(self, pending):
        return bool(
            self._pending is not None
            and self._pending.get("token") is pending.get("token"))

    def _finish(self, ok, message, observation=None):
        pending = self._pending
        if pending is None:
            return
        self._timer.stop()
        self._pending = None
        self._release_direct_download(
            pending,
            remove_part=not bool(pending.get("direct_committed")))
        self.command_finished.emit(
            pending["name"], bool(ok), str(message), observation)

    def _on_timeout(self):
        pending = self._pending
        if pending is not None and pending.get("name") == "browser_download":
            self._finish(False, "直接下载超时（10 分钟）。")
        else:
            self._finish(False, "浏览器操作超时（30 秒）。")

    def _on_render_failed(self, message):
        if self._pending is not None:
            self._finish(False, str(message))

    def _on_download_started(self, download_id, info):
        pending = self._pending
        if pending is None:
            return
        if pending.get("name") not in (
                "browser_click", "browser_fill"):
            return
        pending["stage"] = "downloading"
        pending["download_id"] = str(download_id)
        # 文件大小和网速不可控，下载期间不能套用网页操作的 30 秒
        # 超时；由下载完成、失败或用户停止来决定代理循环何时结束。
        self._timer.stop()

    def _on_download_finished(self, download_id, ok, info):
        pending = self._pending
        if pending is None:
            return
        if str(pending.get("download_id") or "") != str(download_id):
            return
        if pending.get("stage") != "downloading":
            return
        info = info if isinstance(info, dict) else {}
        file_name = str(info.get("file_name") or "下载文件")
        save_path = str(info.get("save_path") or "")
        if ok:
            message = "下载完成：{}".format(file_name)
            if save_path:
                message += "，保存到 {}".format(save_path)
        else:
            detail = str(info.get("message") or "下载失败")
            message = "{}：{}".format(detail, file_name)
        observation = {
            "title": (
                str(getattr(self._window, "windowTitle", lambda: "")())
                or "浏览器下载"),
            "url": (
                str(getattr(self._window, "current_url", lambda: "")())
                or info.get("source_url", "")),
            "download": info,
            "truncated": False,
        }
        self._finish(bool(ok), message, observation)

    def _start_direct_request(self, url, pending):
        """启动不依赖 WebEngine 窗口的直链下载请求。"""
        if not self._current_pending(pending):
            return
        if self._network_manager is None:
            self._network_manager = QNetworkAccessManager(self)
        request = QNetworkRequest(QUrl(str(url)))
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        request.setHeader(
            QNetworkRequest.KnownHeaders.UserAgentHeader,
            f"Mozilla/5.0 AnhuToolbox/{__version__}",
        )
        request.setTransferTimeout(_DIRECT_DOWNLOAD_TIMEOUT_MS)
        reply = self._network_manager.get(request)
        pending["stage"] = "direct_request"
        pending["direct_reply"] = reply
        pending["current_url"] = str(url)
        reply.metaDataChanged.connect(
            lambda item=reply:
            self._on_direct_metadata(item, pending))
        reply.readyRead.connect(
            lambda item=reply:
            self._on_direct_ready_read(item, pending))
        reply.downloadProgress.connect(
            lambda received, total:
            self._on_direct_progress(
                pending, received, total))
        reply.finished.connect(
            lambda item=reply:
            self._on_direct_finished(item, pending))

    @staticmethod
    def _direct_status(reply):
        try:
            value = reply.attribute(
                QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            return int(value) if value is not None else 0
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _same_direct_reply(pending, reply):
        return (
            pending.get("direct_reply") is reply
            and pending.get("name") == "browser_download"
        )

    def _on_direct_metadata(self, reply, pending):
        if not self._current_pending(pending):
            return
        if not self._same_direct_reply(pending, reply):
            return
        if 200 <= self._direct_status(reply) < 300:
            self._prepare_direct_file(reply, pending)

    def _on_direct_ready_read(self, reply, pending):
        if not self._current_pending(pending):
            return
        if not self._same_direct_reply(pending, reply):
            return
        if 200 <= self._direct_status(reply) < 300:
            self._write_direct_data(reply, pending)

    def _on_direct_progress(self, pending, received, total):
        if not self._current_pending(pending):
            return
        info = pending.get("direct_info")
        if not isinstance(info, dict):
            return
        info["received_bytes"] = max(0, int(received))
        info["total_bytes"] = max(0, int(total))
        info["message"] = "正在下载"

    def _prepare_direct_file(self, reply, pending):
        if not self._current_pending(pending):
            return False
        if pending.get("direct_file") is not None:
            return True
        execution_settings = pending.get("execution_settings")
        settings_provider = self._settings_provider
        if isinstance(execution_settings, dict):
            settings_provider = lambda: execution_settings
        directory, error = _download_directory(settings_provider)
        if error:
            self._direct_fail(pending, error)
            return False

        suggested = ""
        disposition = reply.header(
            QNetworkRequest.KnownHeaders.ContentDispositionHeader)
        if disposition:
            message = Message()
            message["Content-Disposition"] = str(disposition)
            suggested = str(message.get_filename() or "")
        if not suggested:
            current_url = str(pending.get("current_url") or "")
            suggested = unquote(
                os.path.basename(urlsplit(current_url).path))
        suggested = sanitize_download_file_name(suggested)
        try:
            file_name = unique_download_file_name(
                directory, suggested)
            save_path = os.path.join(directory, file_name)
            part_path = "{}.part-{}".format(
                save_path, pending.get("download_id"))
            index = 1
            while os.path.exists(part_path):
                part_path = "{}.{}.part-{}".format(
                    save_path, index, pending.get("download_id"))
                index += 1
            handle = open(part_path, "xb")
        except OSError as exc:
            self._direct_fail(
                pending, "无法创建下载文件：{}".format(exc))
            return False

        info = pending.get("direct_info")
        if not isinstance(info, dict):
            info = {
                "download_id": str(pending.get("download_id") or ""),
                "source_url": str(pending.get("url") or ""),
                "directory": directory,
                "received_bytes": 0,
                "total_bytes": 0,
                "state": _download_state_value(
                    QWebEngineDownloadRequest.DownloadState
                    .DownloadInProgress),
                "completed": False,
                "finished": False,
                "ai_triggered": True,
                "direct": True,
            }
            pending["direct_info"] = info
        info.update({
            "file_name": file_name,
            "save_path": save_path,
            "directory": directory,
            "message": "正在下载",
        })
        try:
            total = reply.header(
                QNetworkRequest.KnownHeaders.ContentLengthHeader)
            info["total_bytes"] = max(0, int(total or 0))
        except (TypeError, ValueError):
            pass
        pending["direct_file"] = handle
        pending["direct_save_path"] = save_path
        pending["direct_part_path"] = part_path
        return True

    def _write_direct_data(self, reply, pending):
        if not self._prepare_direct_file(reply, pending):
            return
        if not self._current_pending(pending):
            return
        data = bytes(reply.readAll())
        if not data:
            return
        handle = pending.get("direct_file")
        try:
            handle.write(data)
        except OSError as exc:
            self._direct_fail(
                pending, "写入下载文件失败：{}".format(exc))
            return
        info = pending.get("direct_info")
        if isinstance(info, dict):
            info["received_bytes"] = int(handle.tell())

    def _on_direct_finished(self, reply, pending):
        if not self._current_pending(pending):
            return
        if not self._same_direct_reply(pending, reply):
            return
        status = self._direct_status(reply)
        if status in (301, 302, 303, 307, 308):
            location = bytes(reply.rawHeader("Location")).decode(
                "utf-8", "replace").strip()
            if not location:
                self._direct_fail(
                    pending, "下载重定向缺少目标地址。")
                return
            redirects = int(pending.get("direct_redirects") or 0) + 1
            if redirects > _MAX_DIRECT_REDIRECTS:
                self._direct_fail(
                    pending, "下载重定向次数过多。")
                return
            resolved = QUrl(
                str(pending.get("current_url") or "")
            ).resolved(QUrl(location))
            pending["direct_reply"] = None
            reply.deleteLater()
            try:
                target = normalize_agent_url(resolved.toString())
            except BrowserPolicyError as exc:
                self._direct_fail(pending, str(exc))
                return
            pending["direct_redirects"] = redirects
            pending["current_url"] = target
            pending["stage"] = "direct_check_host"
            self._check_public_host(
                target, pending,
                lambda: self._start_direct_request(target, pending))
            return

        if reply.error() != QNetworkReply.NetworkError.NoError:
            detail = " ".join(
                str(reply.errorString() or "").split())
            self._direct_fail(
                pending,
                "下载失败：{}".format(detail or "网络错误"))
            return
        if not 200 <= status < 300:
            self._direct_fail(
                pending,
                "下载失败：服务器返回 HTTP {}。".format(
                    status or "未知"))
            return
        if not self._prepare_direct_file(reply, pending):
            return
        self._write_direct_data(reply, pending)
        if not self._current_pending(pending):
            return
        handle = pending.get("direct_file")
        part_path = str(pending.get("direct_part_path") or "")
        save_path = str(pending.get("direct_save_path") or "")
        try:
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
        except OSError as exc:
            self._direct_fail(
                pending, "保存下载文件失败：{}".format(exc))
            return
        pending["direct_file"] = None
        try:
            if os.path.exists(save_path):
                directory = os.path.dirname(save_path)
                file_name = unique_download_file_name(
                    directory,
                    os.path.basename(save_path))
                save_path = os.path.join(directory, file_name)
                pending["direct_save_path"] = save_path
                info = pending.get("direct_info")
                if isinstance(info, dict):
                    info["file_name"] = file_name
                    info["save_path"] = save_path
            os.replace(part_path, save_path)
        except OSError as exc:
            self._direct_fail(
                pending, "保存下载文件失败：{}".format(exc))
            return
        pending["direct_committed"] = True
        info = pending.get("direct_info")
        if not isinstance(info, dict):
            info = {}
            pending["direct_info"] = info
        info.update({
            "file_name": os.path.basename(save_path),
            "save_path": save_path,
            "directory": os.path.dirname(save_path),
            "final_url": str(pending.get("current_url") or ""),
            "state": _download_state_value(
                QWebEngineDownloadRequest.DownloadState
                .DownloadCompleted),
            "message": "下载完成",
            "completed": True,
            "finished": True,
        })
        message = "下载完成：{}，保存到 {}".format(
            info["file_name"], save_path)
        observation = {
            "title": "直接下载",
            "url": str(pending.get("current_url") or ""),
            "download": dict(info),
            "truncated": False,
        }
        self._finish(True, message, observation)

    def _direct_fail(self, pending, message):
        if not self._current_pending(pending):
            return
        info = pending.get("direct_info")
        if not isinstance(info, dict):
            info = {
                "download_id": str(pending.get("download_id") or ""),
                "source_url": str(pending.get("url") or ""),
                "received_bytes": 0,
                "total_bytes": 0,
                "completed": False,
                "finished": True,
                "ai_triggered": True,
                "direct": True,
            }
        else:
            info = dict(info)
        info.update({
            "state": _download_state_value(
                QWebEngineDownloadRequest.DownloadState
                .DownloadInterrupted),
            "message": str(message),
            "completed": False,
            "finished": True,
        })
        observation = {
            "title": "直接下载",
            "url": str(pending.get("current_url") or ""),
            "download": info,
            "truncated": False,
        }
        self._finish(False, str(message), observation)

    @staticmethod
    def _release_direct_download(pending, remove_part=True):
        reply = pending.get("direct_reply")
        pending["direct_reply"] = None
        if reply is not None:
            try:
                reply.abort()
            except Exception:
                pass
            reply.deleteLater()
        handle = pending.get("direct_file")
        pending["direct_file"] = None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
        if remove_part:
            part_path = str(pending.get("direct_part_path") or "")
            if part_path:
                try:
                    os.remove(part_path)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass

    def _check_public_host(self, url, pending, continuation):
        parts = urlsplit(url)
        host = str(parts.hostname or "")
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            if not is_public_ip_address(str(literal)):
                self._finish(False, "安小护不能访问本机或局域网地址。")
                return
            continuation()
            return
        token = pending["token"]

        def resolved(result):
            if not self._current_pending(pending):
                return
            if result.error() != QHostInfo.HostInfoError.NoError:
                self._finish(
                    False, "无法解析网页域名：{}".format(
                        result.errorString()))
                return
            addresses = [
                address.toString()
                for address in result.addresses()
            ]
            if (
                not addresses
                or not all(
                    is_public_ip_address(address)
                    for address in addresses)
            ):
                self._finish(
                    False, "安小护不能访问本机或局域网地址。")
                return
            if self._pending.get("token") is token:
                continuation()

        QHostInfo.lookupHost(host, resolved)

    def _with_public_page(self, pending, continuation):
        window = self._window
        if window is None or not window.current_url():
            self._finish(False, "浏览器还没有打开网页。")
            return
        # 用户手动浏览私网页面后，AI 的点击或填写不能沿用私网许可。
        window.set_private_access(False)
        current = window.current_url()
        try:
            normalized = normalize_agent_url(current)
        except BrowserPolicyError as exc:
            self._finish(False, str(exc))
            return
        self._check_public_host(
            normalized, pending, continuation)

    def _load_ai_url(self, url, pending):
        if not self._current_pending(pending):
            return
        pending["stage"] = "loading"
        pending["url"] = url
        self._window.load_url(url, allow_private=False)

    def _on_load_finished(self, ok):
        pending = self._pending
        if pending is None:
            return
        if pending.get("stage") != "loading":
            return
        if not ok:
            self._finish(False, "网页加载失败。")
            return
        try:
            final_url = normalize_agent_url(
                self._window.current_url())
        except BrowserPolicyError as exc:
            self._finish(False, str(exc))
            return
        pending["stage"] = "checking_final_host"

        def checked():
            if not self._current_pending(pending):
                return
            pending["stage"] = "snapshot"
            QTimer.singleShot(
                250, lambda: self._capture_snapshot(pending))

        self._check_public_host(
            final_url, pending, checked)

    def _capture_snapshot(self, pending, prefix=""):
        if not self._current_pending(pending):
            return
        pending["stage"] = "snapshot"
        self._snapshot_url = None
        try:
            current_url = normalize_agent_url(
                self._window.current_url())
        except (AttributeError, BrowserPolicyError) as exc:
            self._finish(
                False,
                str(exc) or "当前网页地址无效。")
            return

        def receive(result):
            if not self._current_pending(pending):
                return
            if not isinstance(result, dict) or not result.get("ok"):
                self._finish(
                    False, "无法读取网页内容。")
                return
            observation, truncated = self._normalize_snapshot(result)
            try:
                observed_url = normalize_agent_url(
                    observation.get("url"))
            except BrowserPolicyError as exc:
                self._finish(False, str(exc))
                return

            def snapshot_checked():
                if not self._current_pending(pending):
                    return
                observation["url"] = observed_url
                self._snapshot_url = observed_url
                title = observation.get("title") or "无标题页面"
                message = "{}已打开并读取网页：{}".format(
                    prefix, title)
                self._finish(True, message, observation)

            self._check_public_host(
                observed_url, pending, snapshot_checked)

        def checked():
            if self._current_pending(pending):
                self._window.snapshot(receive)

        # click/fill 也可能触发导航，所有 AI 快照都必须重新确认
        # 最终页面仍是公网 HTTP(S)，不能只依赖动作开始前的检查。
        self._check_public_host(current_url, pending, checked)

    @staticmethod
    def _normalize_snapshot(result):
        text = str(result.get("text") or "")
        truncated = len(text) > _MAX_PAGE_TEXT
        text = text[:_MAX_PAGE_TEXT]
        elements = []
        for item in list(result.get("elements") or [])[:_MAX_ELEMENTS]:
            if not isinstance(item, dict):
                continue
            ref = str(item.get("ref") or "")
            if not ref.startswith("e"):
                continue
            elements.append({
                "ref": ref,
                "role": str(item.get("role") or "")[:32],
                "label": str(item.get("label") or "")[:240],
                "type": str(item.get("type") or "")[:32],
                "disabled": bool(item.get("disabled")),
                "href": str(item.get("href") or "")[:500],
            })
        observation = {
            "title": str(result.get("title") or "")[:300],
            "url": str(result.get("url") or "")[:2048],
            "text": text,
            "elements": elements,
            "truncated": truncated,
        }
        encoded = json.dumps(
            observation, ensure_ascii=False)
        if len(encoded) > _MAX_SNAPSHOT_CHARS:
            observation["text"] = text[:8_000]
            observation["elements"] = elements[:40]
            observation["truncated"] = True
        return observation, observation["truncated"]

    def _click(self, pending, ref):
        if not self._current_pending(pending):
            return
        # 下载只放行紧邻这次程序化点击的请求，避免页面在等待
        # DNS/安全校验期间自行发起后台下载。
        self._window.arm_ai_download()

        def clicked(result):
            if not self._current_pending(pending):
                return
            if not isinstance(result, dict) or not result.get("ok"):
                error = (
                    result.get("error")
                    if isinstance(result, dict) else
                    "点击网页元素失败。"
                )
                self._finish(False, str(error))
                return
            pending["stage"] = "after_click"
            self._window.arm_ai_download()
            QTimer.singleShot(
                _DOWNLOAD_TRIGGER_MS,
                lambda: self._snapshot_after_click(
                    pending, ref, 0))

        self._window.click_ref(ref, clicked)

    def _snapshot_after_click(
            self, pending, ref, attempt, prefix=None):
        if not self._current_pending(pending):
            return
        if pending.get("stage") == "downloading":
            return
        if pending.get("stage") not in (
                "after_click", "after_fill", "after_upload"):
            return
        if self._window.is_loading() and attempt < 20:
            QTimer.singleShot(
                500,
                lambda: self._snapshot_after_click(
                    pending, ref, attempt + 1, prefix))
            return
        self._capture_snapshot(
            pending,
            prefix=prefix or "已点击 {}，".format(ref))

    def _fill(self, pending, ref, text):
        if not self._current_pending(pending):
            return
        self._window.arm_ai_download()

        def filled(result):
            if not self._current_pending(pending):
                return
            if not isinstance(result, dict) or not result.get("ok"):
                error = (
                    result.get("error")
                    if isinstance(result, dict) else
                    "填写网页表单失败。"
                )
                self._finish(False, str(error))
                return
            pending["stage"] = "after_fill"
            self._window.arm_ai_download()
            QTimer.singleShot(
                _DOWNLOAD_TRIGGER_MS,
                lambda: self._snapshot_after_click(
                    pending, ref, 0,
                    "已填写 {}，".format(ref)))

        self._window.fill_ref(ref, text, filled)

    def _screenshot(self, pending):
        if not self._current_pending(pending):
            return
        result = self._window.screenshot()
        if not isinstance(result, dict) or not result.get("ok"):
            self._finish(
                False,
                str(
                    result.get("error")
                    if isinstance(result, dict)
                    else "无法截取网页画面。"
                ),
            )
            return
        try:
            url = normalize_agent_url(result.get("url"))
        except BrowserPolicyError as exc:
            self._finish(False, str(exc))
            return
        observation = {
            "title": str(result.get("title") or "网页截图")[:300],
            "url": url,
            "screenshot": {
                "path": str(result.get("path") or ""),
                "width": int(result.get("width") or 0),
                "height": int(result.get("height") or 0),
                "size": int(result.get("size") or 0),
            },
            "truncated": False,
        }
        provider = self._settings_provider
        input_image = True
        if callable(provider):
            try:
                values = provider()
                if isinstance(values, dict):
                    input_image = bool(
                        values.get("ai_input_image", True))
            except Exception:
                input_image = True
        screenshot_path = observation["screenshot"]["path"]
        if (
                input_image
                and screenshot_path
                and observation["screenshot"]["size"] <= 8 * 1024 * 1024
        ):
            try:
                with open(screenshot_path, "rb") as handle:
                    image_data = base64.b64encode(
                        handle.read()).decode("ascii")
                observation["screenshot"]["data_url"] = (
                    "data:image/png;base64," + image_data)
            except OSError:
                pass
        self._finish(
            True,
            "已截取当前网页画面：{}×{}".format(
                observation["screenshot"]["width"],
                observation["screenshot"]["height"],
            ),
            observation,
        )

    def _upload(self, pending, ref, paths):
        if not self._current_pending(pending):
            return
        provider = self._settings_provider
        settings = {}
        if callable(provider):
            try:
                values = provider()
                if isinstance(values, dict):
                    settings = values
            except Exception:
                settings = {}
        if permission_mode(settings) == PERMISSION_READ_ONLY:
            self._finish(
                False,
                "当前权限模式为只读，不能把文件上传到网页。",
            )
            return
        scope = permission_scope(settings)
        workspace = normalize_workspace_root(
            settings.get("ai_agent_workspace"))
        if not workspace and scope != PERMISSION_SCOPE_FULL:
            self._finish(
                False,
                "请先在当前对话下方选择项目文件夹，再上传文件。",
            )
            return
        values = []
        try:
            for path in paths or []:
                resolved = resolve_workspace_path(
                    workspace, path, must_exist=True,
                    permission_scope=scope)
                if not resolved.is_file():
                    raise AgentRuntimeError(
                        "上传目标不是普通文件：{}".format(resolved))
                values.append(str(resolved))
        except AgentRuntimeError as exc:
            self._finish(False, str(exc))
            return
        if not values:
            self._finish(False, "没有可上传的文件。")
            return
        if not self._window.arm_upload(values):
            self._finish(False, "无法准备网页文件上传。")
            return
        pending["upload_paths"] = values
        pending["stage"] = "uploading"

        def uploaded(result):
            if not self._current_pending(pending):
                return
            if not isinstance(result, dict) or not result.get("ok"):
                self._finish(
                    False,
                    str(
                        result.get("error")
                        if isinstance(result, dict)
                        else "无法触发网页文件上传。"
                    ),
                )
                return
            page = self._window.page
            if page is None or not bool(
                    getattr(page, "_upload_consumed", False)):
                self._finish(
                    False,
                    "网页没有接受本次文件上传。")
                return
            pending["stage"] = "after_upload"
            QTimer.singleShot(
                250,
                lambda: self._snapshot_after_click(
                    pending, ref, 0,
                    "已上传 {} 个文件，".format(len(values))))

        self._window.upload_ref(ref, uploaded)

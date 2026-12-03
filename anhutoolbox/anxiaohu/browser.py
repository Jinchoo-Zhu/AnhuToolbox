# -*- coding: utf-8 -*-
"""安小护可读取和操作的内嵌 Qt WebEngine 浏览器。"""

import ipaddress
import json
import socket
from urllib.parse import urlsplit, urlunsplit

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtNetwork import QHostInfo
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QPushButton,
    QVBoxLayout, QWidget,
)
from PySide6.QtWebEngineCore import (
    QWebEnginePage, QWebEngineProfile, QWebEngineSettings,
    QWebEngineUrlRequestInterceptor,
)
from PySide6.QtWebEngineWidgets import QWebEngineView

from .browser_policy import (
    BrowserPolicyError, is_allowed_resource_scheme,
    is_public_ip_address, normalize_agent_url, normalize_element_ref,
    normalize_fill_text,
)


_MAX_PAGE_TEXT = 12_000
_MAX_SNAPSHOT_CHARS = 18_000
_MAX_ELEMENTS = 80
_ACTION_TIMEOUT_MS = 30_000
_LOCAL_NAME_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home",
    ".home.arpa",
    ".corp",
)


class BrowserUrlError(ValueError):
    pass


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
        # target="_blank" 在当前安小护浏览器中打开，避免弹出未受控窗口。
        if _host_is_private(self.url().host()):
            return self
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
        self._report_status("已阻止网页选择本地文件。")
        return []


class AgentBrowserWindow(QMainWindow):
    load_finished = Signal(bool)
    render_process_failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._closing_allowed = False
        self.private_access_allowed = False
        self._element_signatures = {}
        self.setWindowTitle("安小护浏览器")
        self.resize(1120, 760)

        root = QWidget()
        root_lo = QVBoxLayout(root)
        root_lo.setContentsMargins(8, 8, 8, 8)
        root_lo.setSpacing(6)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self.back_button = QPushButton("←")
        self.back_button.setToolTip("后退")
        self.forward_button = QPushButton("→")
        self.forward_button.setToolTip("前进")
        self.reload_button = QPushButton("刷新")
        self.reload_button.setToolTip("刷新当前页面")
        self.address = QLineEdit()
        self.address.setPlaceholderText(
            "输入网址，例如 https://example.com")
        self.go_button = QPushButton("打开")
        toolbar.addWidget(self.back_button)
        toolbar.addWidget(self.forward_button)
        toolbar.addWidget(self.reload_button)
        toolbar.addWidget(self.address, 1)
        toolbar.addWidget(self.go_button)
        root_lo.addLayout(toolbar)

        self.profile = QWebEngineProfile(self)
        self.profile.setHttpCacheType(
            QWebEngineProfile.HttpCacheType.MemoryHttpCache)
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
        self.profile.downloadRequested.connect(self._reject_download)
        self.interceptor = _RequestInterceptor(self)
        self.profile.setUrlRequestInterceptor(self.interceptor)

        self.page = _AgentWebPage(self.profile, self)
        settings = self.page.settings()
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows,
            False)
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
        self.page.featurePermissionRequested.connect(
            self._deny_legacy_permission)
        if hasattr(self.page, "permissionRequested"):
            self.page.permissionRequested.connect(
                self._deny_permission)
        self.page.fileSystemAccessRequested.connect(
            self._deny_file_system_access)
        self.page.renderProcessTerminated.connect(
            self._on_render_process_terminated)

        self.view = QWebEngineView()
        self.view.setPage(self.page)
        root_lo.addWidget(self.view, 1)
        self.status_label = QLabel("网页内容来自外部网站，视为不可信数据。")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        root_lo.addWidget(self.status_label)
        self.setCentralWidget(root)

        self.back_button.clicked.connect(self._go_back)
        self.forward_button.clicked.connect(self._go_forward)
        self.reload_button.clicked.connect(self._reload)
        self.go_button.clicked.connect(self._open_address)
        self.address.returnPressed.connect(self._open_address)
        self.page.urlChanged.connect(self._on_url_changed)
        self.page.titleChanged.connect(self._on_title_changed)
        self.page.loadStarted.connect(self._on_load_started)
        self.page.loadFinished.connect(self.load_finished)
        self.page.loadFinished.connect(self._on_load_finished)
        self._update_navigation_buttons()

    def set_status(self, text):
        self.status_label.setText(str(text or ""))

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
        script = r"""
        (() => {
          try {
          const clean = (value, limit) =>
            String(value || '').replace(/\s+/g, ' ').trim().slice(0, limit);
          const visible = (el) => {
            if (!el || !el.isConnected) return false;
            const style = window.getComputedStyle(el);
            const rect = el.getBoundingClientRect();
            return style.display !== 'none'
              && style.visibility !== 'hidden'
              && Number(style.opacity || 1) !== 0
              && rect.width > 0 && rect.height > 0;
          };
          document.querySelectorAll('[data-anhu-agent-ref]').forEach(
            el => el.removeAttribute('data-anhu-agent-ref'));
          const elements = [];
          const candidates = document.querySelectorAll(
            'a[href],button,input,textarea,select,' +
            '[role="button"],[contenteditable="true"]');
          for (const el of candidates) {
            if (elements.length >= 80) break;
            if (!visible(el)) continue;
            const ref = 'e' + (elements.length + 1);
            el.setAttribute('data-anhu-agent-ref', ref);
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
          const text = clean(
            (document.body && document.body.innerText) || '',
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
            self._remember_snapshot(result)
            callback(result)

        self.page.runJavaScript(
            script, self._json_callback(receive))

    def _remember_snapshot(self, result):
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
        self._element_signatures = signatures

    def click_ref(self, ref, callback):
        try:
            ref = normalize_element_ref(ref)
        except BrowserPolicyError as exc:
            callback({"ok": False, "error": str(exc)})
            return
        expected = self._element_signatures.get(ref)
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
          const el = document.querySelector(
            '[data-anhu-agent-ref=' + %s + ']');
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
        self.page.runJavaScript(script, self._json_callback(callback))

    def fill_ref(self, ref, text, callback):
        try:
            ref = normalize_element_ref(ref)
            text = normalize_fill_text(text)
        except BrowserPolicyError as exc:
            callback({"ok": False, "error": str(exc)})
            return
        expected = self._element_signatures.get(ref)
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
          const el = document.querySelector(
            '[data-anhu-agent-ref=' + %s + ']');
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
        self.page.runJavaScript(script, self._json_callback(callback))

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
        self.load_url(url, allow_private=True)
        self.view.setFocus()

    def _go_back(self):
        self.private_access_allowed = True
        self.page.triggerAction(
            QWebEnginePage.WebAction.Back)

    def _go_forward(self):
        self.private_access_allowed = True
        self.page.triggerAction(
            QWebEnginePage.WebAction.Forward)

    def _reload(self):
        self.page.triggerAction(
            QWebEnginePage.WebAction.Reload)

    def _on_url_changed(self, url):
        text = url.toString()
        if not self.address.hasFocus():
            self.address.setText(text)
        self._update_navigation_buttons()

    def _on_title_changed(self, title):
        self.setWindowTitle(
            "{} - 安小护浏览器".format(title)
            if title else "安小护浏览器")

    def _on_load_started(self):
        self._element_signatures = {}
        self.set_status("正在加载…")
        self._update_navigation_buttons()

    def _on_load_finished(self, ok):
        if ok:
            self.set_status(
                "网页已加载。网页内容来自外部网站，视为不可信数据。")
        else:
            self.set_status("网页加载失败。")
        self._update_navigation_buttons()

    def _update_navigation_buttons(self):
        history = self.page.history()
        self.back_button.setEnabled(history.canGoBack())
        self.forward_button.setEnabled(history.canGoForward())

    def _deny_legacy_permission(
            self, security_origin, feature):
        self.page.setFeaturePermission(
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

    def _reject_download(self, download):
        try:
            download.cancel()
        except Exception:
            pass
        self.set_status("已阻止网页下载。")

    def _on_render_process_terminated(self, status, code):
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


class BrowserController(QObject):
    """把异步 WebEngine 操作汇总为安小护动作结果。"""

    command_finished = Signal(str, bool, str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._window = None
        self._pending = None
        self._snapshot_url = None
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
        window = self._ensure_window()
        window.show()
        window.raise_()
        window.activateWindow()
        pending = {
            "name": str(name),
            "arguments": dict(arguments),
            "token": object(),
            "stage": "dns",
        }
        self._pending = pending
        self._timer.start()
        if name in ("browser_click", "browser_fill"):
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
            self._with_public_page(
                pending,
                lambda: self._click(
                    pending, arguments.get("ref")))
            return
        if name == "browser_fill":
            self._with_public_page(
                pending,
                lambda: self._fill(
                    pending,
                    arguments.get("ref"),
                    arguments.get("text"),
                ))
            return
        self._finish(False, "不支持的浏览器操作。")

    def shutdown(self):
        self._timer.stop()
        self._pending = None
        if self._window is not None:
            self._window.allow_close()
            try:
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
        window = AgentBrowserWindow(self)
        window.load_finished.connect(self._on_load_finished)
        window.page.loadStarted.connect(self._on_load_started)
        window.render_process_failed.connect(
            self._on_render_failed)
        self._window = window
        return window

    def _on_load_started(self):
        self._snapshot_url = None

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
        self.command_finished.emit(
            pending["name"], bool(ok), str(message), observation)

    def _on_timeout(self):
        self._finish(False, "浏览器操作超时（30 秒）。")

    def _on_render_failed(self, message):
        if self._pending is not None:
            self._finish(False, str(message))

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
            QTimer.singleShot(
                600, lambda: self._snapshot_after_click(
                    pending, ref, 0))

        self._window.click_ref(ref, clicked)

    def _snapshot_after_click(
            self, pending, ref, attempt, prefix=None):
        if not self._current_pending(pending):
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
            QTimer.singleShot(
                150,
                lambda: self._snapshot_after_click(
                    pending, ref, 0,
                    "已填写 {}，".format(ref)))

        self._window.fill_ref(ref, text, filled)

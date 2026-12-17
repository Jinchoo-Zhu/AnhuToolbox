# -*- coding: utf-8 -*-
"""Remote operations host list and terminal page tests."""

import base64
import os
import tempfile
import unittest
from unittest.mock import patch

import asyncssh
from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QMimeData,
    QObject,
    QPoint,
    QPointF,
    QSize,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabBar,
    QTableWidgetSelectionRange,
    QToolButton,
)

from anhutoolbox.remote.host_dialog import RemoteHostDialog
from anhutoolbox.remote.file_editor import RemoteFileEditorDialog
from anhutoolbox.remote.monitor import LinuxMetricSnapshot
from anhutoolbox.remote.monitor_panel import LinuxMonitorPanel
from anhutoolbox.remote.page import RemoteOperationsPage, RemoteSessionTabBar
from anhutoolbox.remote.sftp import RemoteFileEntry
from anhutoolbox.remote.sftp_panel import RemoteFileBrowser
from anhutoolbox.remote.ssh import HostKeyCandidate
from anhutoolbox.remote.store import RemoteHostInput, RemoteHostStore
from anhutoolbox.remote.transfer_history import TransferHistoryPanel


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
APP = QApplication.instance() or QApplication([])


class _FakeProtector:
    @staticmethod
    def protect(value):
        return "test-v1:" + base64.b64encode(
            str(value).encode("utf-8")).decode("ascii")

    @staticmethod
    def unprotect(value):
        prefix = "test-v1:"
        if not str(value).startswith(prefix):
            raise ValueError("wrong test ciphertext")
        return base64.b64decode(str(value)[len(prefix):]).decode("utf-8")


class _FakeWorker(QObject):
    connected = Signal(object)
    auth_banner_received = Signal(str)
    output_received = Signal(bytes)
    stderr_received = Signal(bytes)
    host_key_required = Signal(object)
    state_changed = Signal(str)
    error_occurred = Signal(str)
    disconnected = Signal(object)
    finished = Signal()

    instances = []

    def __init__(self, store, host_id, parent=None):
        super().__init__(parent)
        self.store = store
        self.host_id = host_id
        self.writes = []
        self.resizes = []
        self.stop_requested = False
        type(self).instances.append(self)

    def start(self):
        host = self.store.get_host(self.host_id)
        self.state_changed.emit("已连接")
        self.connected.emit({
            "host_id": host.id,
            "hostname": host.hostname,
            "port": host.port,
            "username": host.username,
            "server_version": "SSH-2.0-Test",
            "columns": 120,
            "rows": 36,
        })

    def isRunning(self):
        return False

    def write(self, data):
        payload = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        self.writes.append(payload)

    def resize(self, columns, rows):
        self.resizes.append((columns, rows))

    def force_stop(self):
        self.stop_requested = True

    def wait(self, _timeout=None):
        return True


class _HostKeyRetryWorker(_FakeWorker):
    """A first connection that only succeeds after the key is pinned."""

    def __init__(self, store, host_id, parent=None):
        super().__init__(store, host_id, parent)
        self.running = True

    def start(self):
        if len(type(self).instances) == 1:
            return
        self.running = False
        host = self.store.get_host(self.host_id)
        self.state_changed.emit("已连接")
        self.connected.emit({
            "host_id": host.id,
            "hostname": host.hostname,
            "port": host.port,
            "username": host.username,
            "server_version": "SSH-2.0-RetryTest",
            "columns": 120,
            "rows": 36,
        })

    def isRunning(self):
        return self.running

    def force_stop(self):
        self.running = False


class _FakeSFTPWorker(QObject):
    connected = Signal(object)
    request_finished = Signal(str, object)
    request_failed = Signal(str, str)
    progress = Signal(str, int, int)
    host_key_required = Signal(object)
    state_changed = Signal(str)
    error_occurred = Signal(str)
    disconnected = Signal(object)

    instances = []

    def __init__(self, store, host_id, parent=None):
        super().__init__(parent)
        self.store = store
        self.host_id = host_id
        self.running = True
        self.requests = []
        type(self).instances.append(self)

    def start(self):
        self.connected.emit({
            "host_id": self.host_id,
            "hostname": "example.com",
            "home_path": "/home/tester",
        })

    def isRunning(self):
        return self.running

    def _request(self, operation, *args):
        request_id = "sftp-{}".format(len(self.requests) + 1)
        self.requests.append((operation, args, request_id))
        return request_id

    def listdir(self, path):
        return self._request("listdir", path)

    def upload(self, local_path, remote_path):
        return self._request("upload", local_path, remote_path)

    def download(self, remote_path, local_path):
        return self._request("download", remote_path, local_path)

    def mkdir(self, path, mode):
        return self._request("mkdir", path, mode)

    def rename(self, source, destination):
        return self._request("rename", source, destination)

    def stat_optional(self, path):
        return self._request("stat_optional", path)

    def read_text(self, path, max_bytes=None):
        if max_bytes is None:
            return self._request("read_text", path)
        return self._request("read_text", path, max_bytes)

    def write_text(self, path, text):
        return self._request("write_text", path, text)

    def chmod(self, path, mode):
        return self._request("chmod", path, mode)

    def remove(self, path, *, is_dir):
        return self._request("remove", path, is_dir)

    def force_stop(self):
        self.running = False

    def wait(self, _timeout=None):
        return True


class _FakeMonitorWorker(QObject):
    connected = Signal(object)
    snapshot = Signal(object)
    sample_error = Signal(str, int)
    host_key_required = Signal(object)
    state_changed = Signal(str)
    error_occurred = Signal(str)
    disconnected = Signal(object)

    instances = []

    def __init__(self, store, host_id, parent=None):
        super().__init__(parent)
        self.store = store
        self.host_id = host_id
        self.running = True
        type(self).instances.append(self)

    def start(self):
        self.connected.emit({"host_id": self.host_id})
        self.snapshot.emit(LinuxMetricSnapshot(
            captured_at=1.0,
            hostname="prod-linux",
            uptime_seconds=93784,
            load_1=0.5,
            load_5=0.25,
            load_15=0.1,
            running_tasks=2,
            total_tasks=100,
            cpu_percent=12.5,
            memory_total=4 * 1024 ** 3,
            memory_available=3 * 1024 ** 3,
            memory_used=1 * 1024 ** 3,
            swap_total=0,
            swap_used=0,
        ))

    def isRunning(self):
        return self.running

    def force_stop(self):
        self.running = False

    def wait(self, _timeout=None):
        return True


class _StubbornSFTPWorker(_FakeSFTPWorker):
    def __init__(self, store, host_id, parent=None):
        super().__init__(store, host_id, parent)
        self.allow_stop = False

    def isRunning(self):
        return not self.allow_stop

    def wait(self, _timeout=None):
        return self.allow_stop


class _EditorRequests:
    def __init__(self):
        self.reads = []
        self.writes = []

    def read(self, path, on_success, on_error):
        self.reads.append((path, on_success, on_error))
        return "editor-read-{}".format(len(self.reads))

    def write(self, path, text, on_success, on_error):
        self.writes.append((path, text, on_success, on_error))
        return "editor-write-{}".format(len(self.writes))


class _FakeRdpLauncher:
    def __init__(self):
        self.hosts = []
        self.passwords = []

    def launch(self, host, *, password=""):
        self.hosts.append(host)
        self.passwords.append(password)
        return os.path.join(
            tempfile.gettempdir(), "anhu-test-{}.rdp".format(host.hostname))


class _FakeAppSettings:
    def __init__(self, **values):
        self.values = dict(values)
        self.save_count = 0

    def get(self, path, default=None):
        return self.values.get(path, default)

    def set(self, path, value):
        self.values[path] = value

    def save(self):
        self.save_count += 1


class RemoteOperationsPageTests(unittest.TestCase):
    def setUp(self):
        _FakeWorker.instances.clear()
        _FakeSFTPWorker.instances.clear()
        _FakeMonitorWorker.instances.clear()
        self.temp = tempfile.TemporaryDirectory()
        self.store = RemoteHostStore(
            os.path.join(self.temp.name, "remote", "hosts.db"),
            secret_protector=_FakeProtector(),
        )
        self.host = self.store.create_host(RemoteHostInput(
            name="生产服务器",
            hostname="Example.COM",
            port=2222,
            username="root",
            group_name="生产",
            password="secret",
            favorite=True,
        ))

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_host_list_is_grouped_and_terminal_worker_is_wired(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            page._reload_hosts()
            self.assertIs(
                page._workspace_stack.currentWidget(),
                page._idle_workspace,
            )
            idle_tabs = page._idle_workspace.content_tabs
            self.assertTrue(idle_tabs.isHidden())
            self.assertEqual(idle_tabs.count(), 2)
            self.assertEqual(
                [idle_tabs.tabText(index) for index in range(2)],
                ["文件", "命令"],
            )
            self.assertFalse(
                page._idle_workspace.command_panel.send_button.isEnabled())
            self.assertEqual(
                page._idle_workspace.file_view.headerItem().text(0),
                "名称",
            )
            self.assertEqual(
                page._idle_workspace.file_view.columnCount(),
                6,
            )
            self.assertEqual(
                page._idle_workspace.file_view.headerItem().text(5),
                "用户/用户组",
            )
            self.assertEqual(
                page._idle_workspace.file_view.selectionMode(),
                QAbstractItemView.SelectionMode.NoSelection,
            )
            self.assertIn(
                "border: 1px solid #D8E0E8",
                page._idle_workspace.styleSheet(),
            )
            placeholder_text = "连接主机后显示远程文件"
            self.assertGreaterEqual(
                page._idle_workspace.file_view.header().sectionSize(0),
                page._idle_workspace.file_view.fontMetrics()
                .horizontalAdvance(placeholder_text) + 48,
            )
            self.assertEqual(page._host_tree.topLevelItemCount(), 1)
            self.assertGreater(page._host_tree.indentation(), 0)
            self.assertTrue(page._host_tree.rootIsDecorated())
            self.assertTrue(page._host_tree.itemsExpandable())
            branch_style = page._host_tree.styleSheet()
            self.assertIn("show-decoration-selected: 0", branch_style)
            self.assertIn("::branch:selected", branch_style)
            self.assertIn("background: #FFFFFF", branch_style)
            assets_dir = os.path.abspath(
                os.path.join(
                    os.path.dirname(__file__), "..", "anhutoolbox", "assets"))
            for asset_name in (
                    "remote_tree_branch_closed.svg",
                    "remote_tree_branch_open.svg"):
                self.assertIn(asset_name, branch_style)
                self.assertTrue(
                    os.path.isfile(os.path.join(assets_dir, asset_name)))
            group = page._host_tree.topLevelItem(0)
            self.assertEqual(group.text(0), "生产")
            self.assertFalse(group.icon(0).isNull())
            self.assertTrue(group.isExpanded())
            self.assertEqual(group.child(0).text(0), "★ 生产服务器")
            self.assertFalse(group.child(0).icon(0).isNull())
            page._search.setText("root")
            self.assertFalse(group.child(0).isHidden())
            page._search.clear()

            view = page.connect_host(self.host.id)
            self.assertIsNotNone(view)
            self.assertIs(
                page._workspace_stack.currentWidget(),
                page._session_tabs,
            )
            self.assertEqual(page._session_tabs.count(), 1)
            self.assertTrue(view.connected)
            worker = page._workers[view.session_token]
            worker.auth_banner_received.emit(
                "Authorized users only.\nAll activities may be monitored.")
            view.terminal.render_now()
            terminal_text = view.terminal.toPlainText()
            self.assertIn("Authorized users only.", terminal_text)
            self.assertIn("All activities may be monitored.", terminal_text)
            view.terminal.reset_terminal()
            tab_bar = page._session_tabs.tabBar()
            self.assertIsInstance(tab_bar, RemoteSessionTabBar)
            self.assertEqual(tab_bar.tab_name(0), "生产服务器")
            self.assertNotIn("●", tab_bar.tab_name(0))
            tab_controls = tab_bar.tabButton(
                0, QTabBar.ButtonPosition.LeftSide)
            tab_label = tab_controls._label
            self.assertIsInstance(tab_label, QLabel)
            self.assertEqual(
                tab_label.alignment(), Qt.AlignmentFlag.AlignCenter)
            tab_center = tab_bar.tabRect(0).center().x()
            label_center = tab_label.mapTo(
                tab_bar, tab_label.rect().center()).x()
            self.assertLessEqual(abs(tab_center - label_center), 1)
            self.assertEqual(
                tab_bar.tabToolTip(0),
                "生产服务器\nroot@example.com:2222",
            )
            tab_close = tab_controls._close_button
            self.assertIsInstance(tab_close, QToolButton)
            self.assertEqual(tab_close.objectName(), "remoteTabClose")
            self.assertFalse(tab_close.icon().isNull())
            tab_bar._show_close_for(0)
            self.assertFalse(tab_close.isHidden())
            tab_bar._show_close_for(-1)
            self.assertTrue(tab_close.isHidden())
            self.assertTrue(view.terminal.connected)
            self.assertTrue(view._session_header.isHidden())
            self.assertIs(
                view.reconnect_button.parentWidget(),
                view._terminal_page,
            )
            self.assertEqual(
                view.content_splitter.orientation(), Qt.Orientation.Vertical)
            self.assertEqual(view.content_tabs.count(), 2)
            self.assertEqual(
                [view.content_tabs.tabText(index) for index in range(2)],
                ["文件", "命令"])
            self.assertEqual(view.content_tabs.indexOf(view.terminal), -1)
            self.assertEqual(
                view.content_tabs.indexOf(view.monitor_panel), -1)
            self.assertTrue(view.monitor_panel.isHidden())
            self.assertIs(
                view.content_tabs.widget(1), view.command_panel)
            self.assertEqual(len(_FakeSFTPWorker.instances), 1)
            self.assertEqual(len(_FakeMonitorWorker.instances), 1)
            self.assertFalse(page._host_inspector.isHidden())
            self.assertEqual(
                page._host_inspector.host_label.text(), "生产服务器")
            self.assertEqual(
                page._host_inspector.cpu_value.text(), "12.5%")
            self.assertIn(
                "1 天 2 小时",
                page._host_inspector.uptime_value.text())

            worker = _FakeWorker.instances[-1]
            self.assertTrue(worker.resizes)
            view.terminal.data_input.emit("pwd\r")
            self.assertEqual(worker.writes, [b"pwd\r"])
            worker.output_received.emit(b"hello\r\n")
            APP.processEvents()
            self.assertIn("hello", view.terminal.buffer.screen.display[0])

            sftp_worker = _FakeSFTPWorker.instances[0]
            self.assertEqual(
                sftp_worker.requests[0][0:2],
                ("listdir", ("/home/tester",)),
            )
            self.assertEqual(
                view.file_browser.path_edit.text(),
                "/home/tester",
            )
            sftp_worker.request_finished.emit(
                sftp_worker.requests[0][2],
                [RemoteFileEntry(
                    name="app.log",
                    path="./app.log",
                    size=42,
                    mode=0o100644,
                    mtime=1,
                    is_dir=False,
                    is_symlink=False,
                    uid=1000,
                    gid=1001,
                    user="alice",
                    group="developers",
                )],
            )
            APP.processEvents()
            self.assertEqual(view.file_browser.table.rowCount(), 1)
            self.assertEqual(view.file_browser.table.columnCount(), 6)
            self.assertEqual(
                view.file_browser.table.horizontalHeaderItem(5).text(),
                "用户/用户组",
            )
            self.assertIn("app.log", view.file_browser.table.item(0, 0).text())
            self.assertEqual(
                view.file_browser.table.item(0, 5).text(),
                "alice:developers",
            )
            self.assertEqual(
                view.file_browser.table.verticalHeader().defaultSectionSize(),
                22,
            )
            self.assertEqual(
                view.file_browser.table.font().pixelSize(),
                11,
            )
            self.assertIn(
                "border: 1px solid",
                view.file_browser.table.styleSheet(),
            )
            self.assertIn(
                "border: 1px solid #D8E0E8",
                view.file_browser.styleSheet(),
            )
            self.assertEqual(
                view.command_panel.command_tree.focusPolicy(),
                Qt.FocusPolicy.NoFocus,
            )
            self.assertTrue(
                view.command_panel.command_tree.rootIsDecorated(),
            )
            self.assertTrue(
                view.command_panel.command_tree.topLevelItem(0).isExpanded(),
            )
            self.assertTrue(
                view.command_panel.command_tree.topLevelItem(0)
                .child(0).isExpanded(),
            )
            self.assertNotIn(
                "QTreeWidget#remoteCommandTree::branch",
                view.command_panel.styleSheet(),
            )
            self.assertIn(
                "show-decoration-selected: 0",
                view.command_panel.styleSheet(),
            )
            self.assertEqual(
                view.file_browser.directory_tree.topLevelItem(0).text(0),
                "/")

            view.command_panel.editor.setPlainText("uname -a\nuptime")
            view.command_panel.send_button.click()
            self.assertEqual(
                worker.writes[-1], b"uname -a\ruptime\r")

            page._host_inspector.details_button.click()
            APP.processEvents()
            self.assertEqual(len(_FakeMonitorWorker.instances), 1)
            self.assertIsNotNone(view.monitor_dialog)
            self.assertTrue(view.monitor_panel.isVisible())
            self.assertIs(
                view.monitor_panel.parentWidget(), view.monitor_dialog)
            self.assertIn("12.5%", view.monitor_panel.cpu_value.text())
            self.assertIn("prod-linux", view.monitor_panel.hostname_label.text())

            page._close_session(0)
            APP.processEvents()
            self.assertEqual(page._session_tabs.count(), 0)
            self.assertIs(
                page._workspace_stack.currentWidget(),
                page._idle_workspace,
            )
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_new_host_menu_offers_linux_ssh_and_windows_remote_desktop(self):
        page = RemoteOperationsPage(self.temp.name, store=self.store)
        try:
            menu = page._build_new_host_menu()
            actions = menu.actions()
            self.assertEqual(
                [action.text() for action in actions],
                [
                    "新建分组…",
                    "",
                    "SSH 连接(Linux)",
                    "远程桌面连接(Windows)",
                ],
            )
            self.assertEqual(
                [str(action.data()) for action in actions],
                ["__new_group__", "None", "ssh", "rdp"],
            )
        finally:
            page.cleanup()

    def test_host_tree_groups_support_create_rename_and_confirmed_delete(
            self):
        page = RemoteOperationsPage(self.temp.name, store=self.store)
        try:
            with patch(
                    "anhutoolbox.remote.page.get_text",
                    return_value=("运维分组", True)):
                page._create_group()
            self.assertIn("运维分组", self.store.list_group_names())
            current = page._host_tree.currentItem()
            self.assertEqual(current.data(0, Qt.ItemDataRole.UserRole + 1),
                             "group")
            self.assertEqual(
                current.data(0, Qt.ItemDataRole.UserRole + 3),
                "运维分组",
            )
            self.assertFalse(current.icon(0).isNull())
            self.assertFalse(current.isHidden())

            host = self.store.create_host(RemoteHostInput(
                name="ops-node",
                hostname="ops.example.com",
                username="root",
                group_name="运维分组",
                auth_type="agent",
            ))
            page._reload_hosts()
            group_menu = page._build_group_menu("运维分组")
            self.assertEqual(
                [action.text() for action in group_menu.actions()],
                ["修改分组…", "", "删除分组…"],
            )
            with patch(
                    "anhutoolbox.remote.page.get_text",
                    return_value=("生产运维", True)):
                group_menu.actions()[0].trigger()
            self.assertEqual(
                self.store.get_host(host.id).group_name,
                "生产运维",
            )

            with patch(
                    "anhutoolbox.remote.page.ask_yes_no",
                    return_value=True):
                page._build_group_menu("生产运维").actions()[-1].trigger()
            self.assertNotIn("生产运维", self.store.list_group_names())
            self.assertNotIn(
                "ops-node",
                [item.name for item in self.store.list_hosts()],
            )
        finally:
            page.cleanup()

    def test_rdp_dialog_defaults_to_port_3389_and_supports_password_reveal(
            self):
        dialog = RemoteHostDialog(
            self.store, connection_type="rdp")
        try:
            dialog.show()
            APP.processEvents()
            self.assertEqual(dialog.port_spin.value(), 3389)
            self.assertTrue(dialog.auth_combo.isHidden())
            self.assertFalse(dialog.password_edit.isHidden())
            self.assertTrue(dialog.private_key_edit.isHidden())
            self.assertFalse(dialog.password_toggle_action.icon().isNull())
            dialog.name_edit.setText("Windows 测试机")
            dialog.hostname_edit.setText("windows.example.com")
            dialog.username_edit.setText(r"OFFICE\administrator")
            dialog.password_edit.setText("rdp-secret")
            dialog.password_toggle_action.trigger()
            self.assertEqual(
                dialog.password_edit.echoMode(),
                QLineEdit.EchoMode.Normal,
            )
            dialog.password_toggle_action.trigger()
            payload = dialog._credential_values("password")
            self.assertEqual(payload.connection_type, "rdp")
            self.assertEqual(payload.port, 3389)
            self.assertEqual(payload.password, "rdp-secret")
        finally:
            dialog.close()
            dialog.deleteLater()

    def test_rdp_host_launches_mstsc_without_creating_an_ssh_tab(self):
        launcher = _FakeRdpLauncher()
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            rdp_launcher=launcher,
        )
        rdp_host = self.store.create_host(RemoteHostInput(
            name="Windows 主机",
            hostname="windows.example.com",
            port=3389,
            username=r"OFFICE\administrator",
            password="rdp-password",
            connection_type="rdp",
        ))
        try:
            page._reload_hosts()
            self.assertIsNone(page.connect_host(rdp_host.id))
            self.assertEqual(launcher.hosts[0].id, rdp_host.id)
            self.assertEqual(launcher.passwords, ["rdp-password"])
            self.assertEqual(page._session_tabs.count(), 0)
            self.assertTrue(page._last_rdp_profile.endswith(".rdp"))
        finally:
            page.cleanup()

    def test_editing_host_loads_masked_secret_with_reveal_controls(self):
        dialog = RemoteHostDialog(self.store, host=self.host)
        try:
            self.assertEqual(dialog.password_edit.text(), "secret")
            self.assertEqual(
                dialog.password_edit.echoMode(),
                QLineEdit.EchoMode.Password,
            )
            self.assertFalse(dialog.password_toggle_action.icon().isNull())
            self.assertEqual(
                dialog.password_toggle_action.toolTip(), "显示密码")
            dialog.password_toggle_action.trigger()
            self.assertEqual(
                dialog.password_edit.echoMode(),
                QLineEdit.EchoMode.Normal,
            )
            self.assertEqual(
                dialog.password_toggle_action.toolTip(), "隐藏密码")
            dialog.password_toggle_action.trigger()
            self.assertEqual(
                dialog.password_edit.echoMode(),
                QLineEdit.EchoMode.Password,
            )
            self.assertFalse(dialog.passphrase_toggle_action.icon().isNull())
            payload = dialog._credential_values("password")
            self.assertEqual(payload.password, "secret")
            self.assertEqual(dialog.name_edit.text(), "生产服务器")

            dialog.auth_combo.setCurrentIndex(
                dialog.auth_combo.findData("private_key"))
            APP.processEvents()
            self.assertTrue(dialog.password_edit.isHidden())
            self.assertFalse(dialog.private_key_edit.isHidden())
            self.assertFalse(dialog.passphrase_edit.isHidden())
        finally:
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()

    def test_command_category_click_does_not_take_keyboard_focus(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            page.resize(1000, 720)
            page.show()
            APP.processEvents()
            view = page.connect_host(self.host.id)
            view.content_tabs.setCurrentWidget(view.command_panel)
            APP.processEvents()
            tree = view.command_panel.command_tree
            root_item = tree.topLevelItem(0)
            item_rect = tree.visualItemRect(root_item)
            QTest.mouseClick(
                tree.viewport(),
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
                QPoint(item_rect.left() + 5, item_rect.center().y()),
            )
            APP.processEvents()
            self.assertFalse(tree.hasFocus())
            self.assertEqual(tree.currentItem().text(0), "默认分类")
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_sidebar_inspector_follows_the_current_session(self):
        second_host = self.store.create_host(RemoteHostInput(
            name="测试服务器",
            hostname="test.example.com",
            port=22,
            username="deploy",
            group_name="测试",
            password="secret",
        ))
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            first_view = page.connect_host(self.host.id)
            second_view = page.connect_host(second_host.id)
            self.assertEqual(
                page._host_inspector.host_label.text(), "测试服务器")
            self.assertIn(
                "deploy@test.example.com",
                page._host_inspector.address_label.text())

            page._session_tabs.setCurrentWidget(first_view)
            APP.processEvents()
            self.assertEqual(
                page._host_inspector.host_label.text(), "生产服务器")
            self.assertEqual(
                page._host_inspector.cpu_value.text(), "12.5%")

            background_snapshot = LinuxMetricSnapshot(
                captured_at=2.0,
                hostname="test-linux",
                uptime_seconds=120,
                load_1=5.0,
                load_5=4.0,
                load_15=3.0,
                running_tasks=8,
                total_tasks=200,
                cpu_percent=85.0,
                memory_total=8 * 1024 ** 3,
                memory_available=2 * 1024 ** 3,
                memory_used=6 * 1024 ** 3,
                swap_total=0,
                swap_used=0,
            )
            second_view.monitor_panel._on_snapshot(
                _FakeMonitorWorker.instances[1], background_snapshot)
            APP.processEvents()
            self.assertEqual(
                page._host_inspector.host_label.text(), "生产服务器")
            self.assertEqual(
                page._host_inspector.cpu_value.text(), "12.5%")

            page._host_inspector.details_button.click()
            self.assertIsNotNone(first_view.monitor_dialog)
            self.assertIs(
                first_view.monitor_panel.parentWidget(),
                first_view.monitor_dialog,
            )
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_host_sidebar_is_compact_and_omits_redundant_action_buttons(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            page.resize(1280, 820)
            page._reload_hosts()
            page.show()
            APP.processEvents()
            page.connect_host(self.host.id)
            page._host_inspector.update_snapshot(LinuxMetricSnapshot(
                captured_at=1.0,
                hostname="prod-linux",
                uptime_seconds=7 * 86400 + 22 * 3600,
                load_1=0.4,
                load_5=0.38,
                load_15=0.44,
                running_tasks=2,
                total_tasks=668,
                cpu_percent=4.0,
                memory_total=int(14.3 * 1024 ** 3),
                memory_available=int(9.4 * 1024 ** 3),
                memory_used=int(4.9 * 1024 ** 3),
                swap_total=int(7.9 * 1024 ** 3),
                swap_used=0,
            ))
            APP.processEvents()

            inspector = page._host_inspector
            caption = inspector.findChild(QLabel, "remoteInspectorCaption")
            self.assertIsNotNone(caption)
            self.assertLessEqual(
                inspector.host_label.geometry().top()
                - caption.geometry().bottom(),
                14,
            )
            self.assertGreaterEqual(
                inspector.memory_value.height(),
                inspector.memory_value.heightForWidth(
                    inspector.memory_value.width()),
            )
            inspector_bottom = inspector.mapTo(
                page.host_panel,
                QPoint(0, inspector.height()),
            ).y()
            self.assertLessEqual(
                abs(inspector_bottom - (page.host_panel.height() - 10)),
                2,
            )
            self.assertGreater(
                page._host_tree.height(),
                inspector.height(),
            )
            visible_texts = {
                button.text()
                for button in page.host_panel.findChildren(QPushButton)
                if button.isVisible()
            }
            self.assertNotIn("连接", visible_texts)
            self.assertNotIn("编辑", visible_texts)
            self.assertNotIn("删除", visible_texts)
            self.assertFalse(hasattr(page, "_connect_button"))
            self.assertFalse(hasattr(page, "_edit_button"))
            self.assertFalse(hasattr(page, "_delete_button"))
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_deleting_selected_host_confirms_and_removes_it(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            page._reload_hosts(selected_id=self.host.id)
            with patch(
                "anhutoolbox.remote.page.ask_yes_no",
                return_value=True,
            ) as confirm:
                page._delete_selected_host()

            confirm.assert_called_once()
            self.assertIn("删除", confirm.call_args.kwargs["confirm_text"])
            self.assertEqual(self.store.list_hosts(), [])
            self.assertEqual(page._host_tree.topLevelItemCount(), 1)
            self.assertEqual(page._host_tree.topLevelItem(0).childCount(), 0)
            self.assertIn("生产", self.store.list_group_names())
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_remote_chrome_stays_light_while_the_terminal_remains_dark(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            page.resize(1280, 820)
            page.show()
            APP.processEvents()
            view = page.connect_host(self.host.id)
            view.content_tabs.setCurrentWidget(view.file_browser)
            APP.processEvents()
            self.assertEqual(
                view.terminal.mapTo(view, QPoint(0, 0)).y(),
                0,
            )

            image = page.grab().toImage()

            def sample(widget, point):
                return image.pixelColor(widget.mapTo(page, point))

            session_tab = sample(
                page._session_tabs.tabBar(), QPoint(4, 4))
            content_tab = sample(
                view.content_tabs.tabBar(), QPoint(4, 4))
            content_surface = sample(
                view.content_tabs,
                QPoint(
                    4,
                    view.content_tabs.tabBar().height() + 8,
                ),
            )
            terminal_surface = sample(
                view.terminal.viewport(),
                QPoint(
                    max(20, view.terminal.viewport().width() - 24),
                    max(20, view.terminal.viewport().height() - 24),
                ),
            )

            for color in (
                session_tab,
                content_tab,
                content_surface,
            ):
                self.assertGreater(
                    color.lightness(),
                    120,
                    msg="remote chrome used an unexpectedly dark color: "
                    + color.name(),
                )
            self.assertLess(
                terminal_surface.lightness(),
                100,
                msg="terminal surface should retain the dark command area",
            )
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_remote_directory_tree_navigates_to_a_subfolder(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[0]
            worker.request_finished.emit(
                worker.requests[0][2],
                [
                    RemoteFileEntry(
                        name="logs",
                        path="./logs",
                        size=0,
                        mode=0o040755,
                        mtime=1,
                        is_dir=True,
                        is_symlink=False,
                    ),
                    RemoteFileEntry(
                        name="readme.txt",
                        path="./readme.txt",
                        size=10,
                        mode=0o100644,
                        mtime=1,
                        is_dir=False,
                        is_symlink=False,
                    ),
                ],
            )
            APP.processEvents()

            root = browser.directory_tree.topLevelItem(0)
            self.assertEqual(root.text(0), "/")
            home = root.child(0)
            self.assertEqual(home.text(0), "home")
            tester = home.child(0)
            self.assertEqual(tester.text(0), "tester")
            self.assertEqual(tester.childCount(), 1)
            self.assertEqual(tester.child(0).text(0), "logs")
            browser.directory_tree.itemClicked.emit(tester.child(0), 0)
            self.assertEqual(
                worker.requests[-1][0:2],
                ("listdir", ("/home/tester/logs",)),
            )
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_directory_tree_keeps_every_absolute_path_level(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[0]
            worker.request_finished.emit(
                worker.requests[0][2],
                [],
            )
            APP.processEvents()

            browser.navigate("/usr/local/bin")
            self.assertEqual(browser.path_edit.text(), "/usr/local/bin")
            current_request = worker.requests[-1][2]
            worker.request_finished.emit(current_request, [])
            APP.processEvents()

            root = browser.directory_tree.topLevelItem(0)
            self.assertEqual(root.text(0), "/")
            usr = next(
                root.child(index)
                for index in range(root.childCount())
                if root.child(index).text(0) == "usr"
            )
            self.assertEqual(usr.child(0).text(0), "local")
            self.assertEqual(
                usr.child(0).child(0).text(0),
                "bin",
            )
            self.assertEqual(
                usr.child(0).child(0).data(
                    0,
                    Qt.ItemDataRole.UserRole,
                ),
                "/usr/local/bin",
            )
            requested_paths = {
                operation_args[0]
                for operation, operation_args, _request_id in worker.requests
                if operation == "listdir" and operation_args
            }
            self.assertIn("/", requested_paths)
            self.assertIn("/usr", requested_paths)
            self.assertIn("/usr/local", requested_paths)
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_file_table_supports_multi_select_f2_and_confirmed_delete(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            view.content_tabs.setCurrentWidget(view.file_browser)
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[0]
            browser._loading_directory = False
            browser._navigation_request_id = None
            browser._populate([
                RemoteFileEntry(
                    name="alpha.txt",
                    path="/alpha.txt",
                    size=1,
                    mode=0o100644,
                    mtime=1,
                    is_dir=False,
                    is_symlink=False,
                ),
                RemoteFileEntry(
                    name="beta.txt",
                    path="/beta.txt",
                    size=2,
                    mode=0o100644,
                    mtime=1,
                    is_dir=False,
                    is_symlink=False,
                ),
            ])
            APP.processEvents()

            self.assertEqual(
                browser.table.selectionMode(),
                QAbstractItemView.SelectionMode.ExtendedSelection,
            )
            browser.table.setRangeSelected(
                QTableWidgetSelectionRange(0, 0, 1, 5), True)
            APP.processEvents()
            self.assertEqual(len(browser._selected_entries()), 2)

            with patch(
                "anhutoolbox.remote.sftp_panel.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Yes,
            ) as confirm:
                QTest.keyClick(browser.table, Qt.Key.Key_Delete)
                APP.processEvents()

            self.assertIn("2", confirm.call_args[0][2])
            remove_requests = [
                request for request in worker.requests
                if request[0] == "remove"
            ]
            self.assertEqual(len(remove_requests), 2)
            self.assertEqual(
                {request[1][0] for request in remove_requests},
                {"/alpha.txt", "/beta.txt"},
            )

            browser.table.clearSelection()
            browser.table.selectRow(0)
            QTest.keyClick(browser.table, Qt.Key.Key_F2)
            APP.processEvents()
            editor = browser.table.viewport().findChild(QLineEdit)
            self.assertIsNotNone(editor)
            self.assertEqual(editor.objectName(), "remoteSftpNameEditor")
            item_rect = browser.table.visualItemRect(
                browser.table.item(0, 0))
            self.assertEqual(
                editor.geometry(), item_rect.adjusted(22, 1, -2, -1))
            self.assertGreater(
                editor.geometry().left(),
                item_rect.left() + browser.table.iconSize().width(),
            )
            self.assertLessEqual(
                abs(editor.geometry().center().y()
                    - item_rect.center().y()),
                1,
            )
            editor.setText("renamed.txt")
            QTest.keyClick(editor, Qt.Key.Key_Return)
            APP.processEvents()

            rename_requests = [
                request for request in worker.requests
                if request[0] == "rename"
            ]
            self.assertEqual(len(rename_requests), 1)
            self.assertEqual(
                rename_requests[0][1],
                ("/alpha.txt", "/renamed.txt"),
            )

            browser.table.setRangeSelected(
                QTableWidgetSelectionRange(0, 0, 1, 5), True)
            APP.processEvents()
            class _NoopMenu:
                def exec(self, *_args):
                    return None

            position = browser.table.visualItemRect(
                browser.table.item(1, 0)).center()
            with patch.object(
                browser,
                "_build_context_menu",
                return_value=_NoopMenu(),
            ):
                browser._show_context_menu(position)
            self.assertEqual(len(browser._selected_entries()), 2)
            menu = browser._build_context_menu()
            delete_labels = [
                action.text()
                for action in menu.actions()
                if action.text().startswith("删除所选")
            ]
            self.assertEqual(delete_labels, ["删除所选 2 项…"])
            menu.deleteLater()
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_selecting_a_key_file_clears_an_existing_inline_key(self):
        inline_key = asyncssh.generate_private_key("ssh-ed25519")
        host = self.store.create_host(RemoteHostInput(
            name="私钥主机",
            hostname="key.example.com",
            port=22,
            username="root",
            auth_type="private_key",
            private_key=inline_key.export_private_key(
                "openssh", passphrase=None).decode("ascii"),
        ))
        key_path = os.path.join(self.temp.name, "id_ed25519")
        file_key = asyncssh.generate_private_key("ssh-ed25519")
        with open(key_path, "wb") as stream:
            stream.write(file_key.export_private_key(
                "openssh", passphrase=None))

        dialog = RemoteHostDialog(self.store, host=host)
        try:
            dialog.auth_combo.setCurrentIndex(
                dialog.auth_combo.findData("private_key"))
            dialog.private_key_edit.setText(key_path)
            payload = dialog._credential_values("private_key")
            self.assertEqual(payload.private_key, "")
            self.assertEqual(payload.private_key_path, key_path)
            updated = self.store.update_host(host.id, payload)
            credentials = self.store.credentials(updated.id)
            self.assertEqual(credentials.private_key, "")
            self.assertEqual(credentials.private_key_path, key_path)
        finally:
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()

    def test_auxiliary_host_key_is_pinned_before_sftp_retry(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            view.content_tabs.setCurrentWidget(view.file_browser)
            APP.processEvents()
            self.assertEqual(len(_FakeSFTPWorker.instances), 1)
            first_worker = _FakeSFTPWorker.instances[0]
            candidate = HostKeyCandidate(
                hostname="example.com",
                port=2222,
                algorithm="ssh-ed25519",
                public_key="ssh-ed25519 AAAATEST",
                fingerprint="SHA256:testfingerprint",
            )
            with patch(
                "anhutoolbox.remote.page.HostKeyTrustDialog"
            ) as dialog_class:
                dialog_class.return_value.exec.return_value = 1
                view.file_browser.host_key_required.emit(candidate)
            self.assertFalse(first_worker.running)
            self.assertEqual(len(_FakeSFTPWorker.instances), 2)
            trusted = self.store.get_host_key(
                "example.com", 2222, "ssh-ed25519")
            self.assertEqual(trusted.fingerprint, candidate.fingerprint)
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_first_terminal_host_key_trust_reconnects_without_stalling(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_HostKeyRetryWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            self.assertTrue(view.content_tabs.isHidden())
            first_worker = _HostKeyRetryWorker.instances[0]
            candidate = HostKeyCandidate(
                hostname=self.host.hostname,
                port=self.host.port,
                algorithm="ssh-ed25519",
                public_key="ssh-ed25519 AAAATEST",
                fingerprint="SHA256:testfingerprint",
            )
            with patch(
                "anhutoolbox.remote.page.HostKeyTrustDialog"
            ) as dialog_class:
                dialog_class.return_value.exec.return_value = 1
                first_worker.host_key_required.emit(candidate)
            APP.processEvents()

            self.assertEqual(view.status_label.text(), "正在建立 SSH 会话")
            self.assertEqual(
                page._host_inspector.status_label.text(),
                "正在建立 SSH 会话",
            )
            self.assertEqual(len(_HostKeyRetryWorker.instances), 1)
            self.assertTrue(first_worker.running)

            first_worker.running = False
            first_worker.finished.emit()
            QTest.qWait(20)
            APP.processEvents()

            self.assertEqual(len(_HostKeyRetryWorker.instances), 2)
            self.assertTrue(view.connected)
            self.assertFalse(view.content_tabs.isHidden())
            self.assertEqual(view.status_label.text(), "已连接")
            self.assertEqual(page._host_inspector.status_label.text(), "已连接")

            view.mark_disconnected({"summary": "测试断开"})
            self.assertTrue(view.content_tabs.isHidden())
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_stale_directory_responses_do_not_replace_the_current_navigation(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            view.content_tabs.setCurrentWidget(view.file_browser)
            APP.processEvents()
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[0]

            browser.navigate("/first")
            first_request = worker.requests[-1][2]
            browser.navigate("/second")
            second_request = worker.requests[-1][2]
            worker.request_finished.emit(first_request, [])
            worker.request_failed.emit(first_request, "stale failure")
            APP.processEvents()

            self.assertEqual(browser.path_edit.text(), "/second")
            self.assertNotEqual(browser._current_path, "/first")
            self.assertTrue(browser._loading_directory)

            worker.request_finished.emit(second_request, [])
            APP.processEvents()
            self.assertEqual(browser._current_path, "/second")
            self.assertFalse(browser._loading_directory)
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_terminal_tab_completion_keeps_focus_and_sends_navigation_keys(
            self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            page.resize(1100, 720)
            page.show()
            APP.processEvents()
            view = page.connect_host(self.host.id)
            self.assertIsNotNone(view)
            view.terminal.setFocus()
            APP.processEvents()
            self.assertIs(APP.focusWidget(), view.terminal)

            QTest.keyClick(view.terminal, Qt.Key.Key_Tab)
            QTest.keyClick(
                view.terminal,
                Qt.Key.Key_Tab,
                Qt.KeyboardModifier.ShiftModifier,
            )
            APP.processEvents()

            worker = _FakeWorker.instances[-1]
            self.assertEqual(worker.writes, [b"\t", b"\x1b[Z"])
            self.assertIs(APP.focusWidget(), view.terminal)
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_close_button_mouse_click_closes_the_session_tab(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            page.resize(1100, 720)
            page.show()
            APP.processEvents()
            view = page.connect_host(self.host.id)
            self.assertIsNotNone(view)
            APP.processEvents()

            tab_bar = page._session_tabs.tabBar()
            tab_bar._show_close_for(0)
            controls = tab_bar.tabButton(
                0, QTabBar.ButtonPosition.LeftSide)
            close_button = controls._close_button
            self.assertTrue(close_button.isVisible())
            QTest.mouseClick(
                close_button,
                Qt.MouseButton.LeftButton,
                pos=close_button.rect().center(),
            )
            APP.processEvents()

            self.assertEqual(page._session_tabs.count(), 0)
            self.assertNotIn(view.session_token, page._sessions)
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_retired_terminal_worker_cannot_write_into_the_new_session_view(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            old_worker = _FakeWorker.instances[0]
            page._start_worker(view)
            new_worker = _FakeWorker.instances[1]
            self.assertIsNot(old_worker, new_worker)

            old_worker.output_received.emit(b"stale output\r\n")
            APP.processEvents()
            self.assertNotIn(
                "stale output", view.terminal.buffer.screen.display[0])

            new_worker.output_received.emit(b"current output\r\n")
            APP.processEvents()
            self.assertIn(
                "current output", view.terminal.buffer.screen.display[0])
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_retired_monitor_worker_cannot_replace_current_metrics(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            view.show_monitor_details()
            APP.processEvents()
            old_worker = _FakeMonitorWorker.instances[0]
            view.monitor_panel._start_worker()
            new_worker = _FakeMonitorWorker.instances[1]
            self.assertIsNot(old_worker, new_worker)

            old_worker.snapshot.emit(LinuxMetricSnapshot(
                captured_at=2.0,
                hostname="stale-host",
                uptime_seconds=1,
                load_1=0,
                load_5=0,
                load_15=0,
                running_tasks=1,
                total_tasks=1,
                cpu_percent=99.0,
                memory_total=1,
                memory_available=1,
                memory_used=0,
                swap_total=0,
                swap_used=0,
            ))
            APP.processEvents()
            self.assertIn(
                "prod-linux", view.monitor_panel.hostname_label.text())
            self.assertIn("12.5%", view.monitor_panel.cpu_value.text())
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_windows_upload_path_uses_only_the_local_file_name(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            view.content_tabs.setCurrentWidget(view.file_browser)
            APP.processEvents()
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[0]
            browser._current_path = "/incoming"
            browser._loading_directory = False
            local_path = r"C:\tmp\report.txt"
            with patch(
                "anhutoolbox.remote.sftp_panel.QFileDialog.getOpenFileName",
                return_value=(local_path, ""),
            ):
                browser._upload()

            operation, args, request_id = worker.requests[-1]
            self.assertEqual(operation, "stat_optional")
            self.assertEqual(args, ("/incoming/report.txt",))
            worker.request_finished.emit(request_id, None)
            operation, args, _request_id = worker.requests[-1]
            self.assertEqual(operation, "upload")
            self.assertEqual(args, (local_path, "/incoming/report.txt"))
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_dragging_local_files_uploads_them_one_at_a_time(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            view.content_tabs.setCurrentWidget(view.file_browser)
            APP.processEvents()
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[0]
            browser._current_path = "/incoming"
            browser._loading_directory = False

            first_path = os.path.join(self.temp.name, "first.txt")
            second_path = os.path.join(self.temp.name, "second.txt")
            folder_path = os.path.join(self.temp.name, "folder")
            with open(first_path, "w", encoding="utf-8") as handle:
                handle.write("first")
            with open(second_path, "w", encoding="utf-8") as handle:
                handle.write("second")
            os.mkdir(folder_path)

            mime = QMimeData()
            mime.setUrls([
                QUrl.fromLocalFile(first_path),
                QUrl.fromLocalFile(second_path),
                QUrl.fromLocalFile(folder_path),
            ])
            enter = QDragEnterEvent(
                QPoint(20, 20),
                Qt.DropAction.CopyAction,
                mime,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(browser.table.viewport(), enter)
            self.assertTrue(enter.isAccepted())
            self.assertIn("2 个文件", browser.status_label.text())
            self.assertIn("跳过 1 个文件夹", browser.status_label.text())

            drop = QDropEvent(
                QPointF(20, 20),
                Qt.DropAction.CopyAction,
                mime,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(browser.table.viewport(), drop)
            self.assertTrue(drop.isAccepted())

            stat_requests = [
                row for row in worker.requests if row[0] == "stat_optional"]
            self.assertEqual(
                stat_requests[0][1], ("/incoming/first.txt",))
            worker.request_finished.emit(stat_requests[0][2], None)
            uploads = [
                row for row in worker.requests if row[0] == "upload"]
            self.assertEqual(len(uploads), 1)
            self.assertEqual(
                uploads[0][1],
                (first_path, "/incoming/first.txt"),
            )

            worker.request_finished.emit(
                uploads[0][2],
                {"local_path": first_path, "size": 5},
            )
            APP.processEvents()
            stat_requests = [
                row for row in worker.requests if row[0] == "stat_optional"]
            self.assertEqual(
                stat_requests[-1][1], ("/incoming/second.txt",))
            worker.request_finished.emit(stat_requests[-1][2], None)
            uploads = [
                row for row in worker.requests if row[0] == "upload"]
            self.assertEqual(len(uploads), 2)
            self.assertEqual(
                uploads[-1][1],
                (second_path, "/incoming/second.txt"),
            )
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_transfer_history_tracks_browser_upload_lifecycle(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            page.resize(1400, 820)
            page.show()
            APP.processEvents()
            self.assertFalse(page._transfer_history.isVisible())
            self.assertIsNone(page._session_tabs.cornerWidget(
                Qt.Corner.TopRightCorner))
            toggle = page._transfer_history_toggle
            self.assertEqual(toggle.size(), QSize(28, 28))
            self.assertEqual(toggle.text(), "")
            self.assertFalse(toggle.icon().isNull())
            self.assertEqual(toggle.iconSize(), QSize(18, 18))
            icon_image = toggle.icon().pixmap(toggle.iconSize()).toImage()
            self.assertFalse(icon_image.isNull())
            self.assertEqual(icon_image.size(), QSize(18, 14))
            self.assertTrue(any(
                icon_image.pixelColor(x, y).alpha() > 0
                for x in range(icon_image.width())
                for y in range(icon_image.height())
            ))
            self.assertEqual(toggle.accessibleName(), "传输记录")

            view = page.connect_host(self.host.id)
            view.content_tabs.setCurrentWidget(view.file_browser)
            APP.processEvents()
            self.assertTrue(page._transfer_history_toggle.isVisible())
            tab_bar = page._session_tabs.tabBar()
            toggle_center = page._transfer_history_toggle.mapTo(
                page, QPoint(
                    0, page._transfer_history_toggle.height() // 2)
            ).y()
            tab_center = tab_bar.mapTo(
                page, QPoint(0, tab_bar.tabRect(0).center().y())
            ).y()
            self.assertLessEqual(abs(toggle_center - tab_center), 1)
            tab_controls = tab_bar.tabButton(
                0, QTabBar.ButtonPosition.LeftSide)
            tab_label = tab_controls.findChild(
                QLabel, "remoteSessionTabLabel")
            label_center = tab_label.mapTo(
                page, tab_label.rect().center()).y()
            self.assertLessEqual(abs(toggle_center - label_center), 2)
            toggle_right = page._transfer_history_toggle.mapTo(
                page, QPoint(page._transfer_history_toggle.width(), 0)
            ).x()
            self.assertEqual(toggle_right + 6, page.width())
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[-1]
            browser._current_path = "/incoming"
            browser._loading_directory = False
            local_path = os.path.join(self.temp.name, "history-upload.bin")
            with open(local_path, "wb") as stream:
                stream.write(b"x" * 600)

            events = []
            browser.transfer_event.connect(events.append)
            browser._upload_to(
                local_path,
                "/incoming/history-upload.bin",
                "history-upload.bin",
            )
            operation, _args, request_id = worker.requests[-1]
            self.assertEqual(operation, "upload")
            self.assertEqual(events[-1]["kind"], "started")
            self.assertEqual(events[-1]["direction"], "upload")
            self.assertTrue(page._transfer_history.isVisible())
            self.assertFalse(page._transfer_history_toggle.isVisible())
            self.assertEqual(
                page._transfer_history.x()
                + page._transfer_history.width()
                + 6,
                page.width(),
            )
            self.assertEqual(page._transfer_history.y(), 8)

            worker.progress.emit(request_id, 300, 600)
            APP.processEvents()
            self.assertEqual(
                page._transfer_history.tree.topLevelItem(0).text(2),
                "50%",
            )

            worker.request_finished.emit(request_id, {
                "local_path": local_path,
                "remote_path": "/incoming/history-upload.bin",
                "size": 600,
            })
            APP.processEvents()
            self.assertEqual(events[-1]["kind"], "completed")
            self.assertEqual(
                page._transfer_history.tree.topLevelItem(0).text(2),
                "已完成",
            )
            self.assertEqual(
                len(page._transfer_history.records),
                1,
            )
            self.assertIn(
                "/incoming/history-upload.bin",
                page._transfer_history.tree.topLevelItem(0).toolTip(1),
            )

            page._collapse_transfer_history()
            APP.processEvents()
            self.assertFalse(page._transfer_history.isVisible())
            self.assertTrue(page._transfer_history_toggle.isVisible())
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_terminal_background_selection_persists_and_clears(self):
        image_path = os.path.join(self.temp.name, "terminal-background.png")
        image = QImage(80, 60, QImage.Format.Format_RGB32)
        image.fill(QColor("#2A7F62"))
        self.assertTrue(image.save(image_path))
        settings = _FakeAppSettings()
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
            settings_api=settings,
        )
        try:
            view = page.connect_host(self.host.id)
            self.assertFalse(view.terminal.has_background_image)
            with patch(
                "anhutoolbox.remote.page.QFileDialog.getOpenFileName",
                return_value=(image_path, "图片文件 (*.png)"),
            ):
                view.terminal.background_requested.emit()
            self.assertTrue(view.terminal.has_background_image)
            self.assertEqual(
                settings.values["remote.terminal_background"], image_path)
            self.assertEqual(settings.save_count, 1)

            view.terminal.background_cleared.emit()
            self.assertFalse(view.terminal.has_background_image)
            self.assertEqual(
                settings.values["remote.terminal_background"], "")
            self.assertEqual(settings.save_count, 2)

            restored_settings = _FakeAppSettings(**{
                "remote.terminal_background": image_path,
            })
            restored_page = RemoteOperationsPage(
                self.temp.name,
                store=self.store,
                worker_factory=_FakeWorker,
                sftp_worker_factory=_FakeSFTPWorker,
                monitor_worker_factory=_FakeMonitorWorker,
                settings_api=restored_settings,
            )
            try:
                restored_view = restored_page.connect_host(self.host.id)
                self.assertTrue(
                    restored_view.terminal.has_background_image)
            finally:
                restored_page.cleanup()
                restored_page.deleteLater()
                APP.processEvents()
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_transfer_history_panel_tracks_download_failure_and_clear(self):
        panel = TransferHistoryPanel()
        try:
            self.assertEqual(panel.minimize_button.size().width(), 22)
            self.assertEqual(panel.minimize_button.size().height(), 22)
            panel.update_event({
                "transfer_id": "download-1",
                "kind": "started",
                "direction": "download",
                "name": "release.jar",
                "host_name": "生产服务器",
                "remote_path": "/srv/release.jar",
                "local_path": r"E:\Downloads\release.jar",
                "total": 1000,
            })
            panel.update_event({
                "transfer_id": "download-1",
                "kind": "progress",
                "transferred": 450,
                "total": 1000,
            })
            panel.update_event({
                "transfer_id": "download-1",
                "kind": "failed",
                "message": "目标文件被占用",
            })
            panel.update_event({
                "transfer_id": "upload-1",
                "kind": "started",
                "direction": "upload",
                "name": "config.yml",
                "host_name": "生产服务器",
                "local_path": r"E:\work\config.yml",
                "remote_path": "/srv/config.yml",
                "total": 200,
            })

            self.assertEqual(panel.tree.topLevelItemCount(), 2)
            statuses = {
                panel.tree.topLevelItem(index).text(1):
                panel.tree.topLevelItem(index).text(2)
                for index in range(panel.tree.topLevelItemCount())
            }
            self.assertEqual(statuses["release.jar"], "失败")
            self.assertEqual(statuses["config.yml"], "0%")
            self.assertTrue(panel.clear_button.isEnabled())

            panel.clear_finished()
            self.assertEqual(panel.tree.topLevelItemCount(), 1)
            self.assertEqual(
                panel.tree.topLevelItem(0).text(1),
                "config.yml",
            )
            self.assertFalse(panel.clear_button.isEnabled())
        finally:
            panel.deleteLater()
            APP.processEvents()

    def test_transfer_history_context_menu_opens_reveals_deletes_and_clears(
            self):
        with tempfile.TemporaryDirectory() as folder:
            local_path = os.path.join(folder, "release.jar")
            with open(local_path, "wb") as stream:
                stream.write(b"release")

            panel = TransferHistoryPanel()
            try:
                self.assertEqual(
                    panel.tree.contextMenuPolicy(),
                    Qt.ContextMenuPolicy.CustomContextMenu,
                )
                panel.update_event({
                    "transfer_id": "download-open",
                    "kind": "completed",
                    "direction": "download",
                    "name": "release.jar",
                    "host_name": "生产服务器",
                    "remote_path": "/srv/release.jar",
                    "local_path": local_path,
                    "size": 7,
                    "transferred": 7,
                    "total": 7,
                })

                menu = panel._transfer_context_menu("download-open")
                try:
                    actions = menu.actions()
                    self.assertEqual(
                        [action.text() for action in actions
                         if not action.isSeparator()],
                        ["打开", "打开所在位置", "删除", "清空"],
                    )
                    self.assertTrue(actions[2].isSeparator())
                    action_map = {
                        action.text(): action for action in actions
                        if not action.isSeparator()
                    }

                    with patch(
                            "anhutoolbox.remote.transfer_history."
                            "QDesktopServices.openUrl",
                            return_value=True) as open_url:
                        action_map["打开"].trigger()
                    opened_url = open_url.call_args.args[0]
                    self.assertEqual(
                        os.path.normcase(opened_url.toLocalFile()),
                        os.path.normcase(local_path),
                    )

                    with patch(
                            "anhutoolbox.remote.transfer_history."
                            "QProcess.startDetached",
                            return_value=(True, 1234)) as start_detached:
                        action_map["打开所在位置"].trigger()
                    self.assertEqual(
                        start_detached.call_args.args[0],
                        "explorer.exe",
                    )
                    self.assertEqual(
                        start_detached.call_args.args[1],
                        ["/select,", os.path.normpath(local_path)],
                    )
                finally:
                    menu.deleteLater()

                panel.update_event({
                    "transfer_id": "download-clear",
                    "kind": "completed",
                    "direction": "download",
                    "name": "second.jar",
                    "host_name": "生产服务器",
                    "local_path": os.path.join(folder, "second.jar"),
                })
                panel.update_event({
                    "transfer_id": "upload-running",
                    "kind": "started",
                    "direction": "upload",
                    "name": "running.txt",
                    "host_name": "生产服务器",
                    "local_path": os.path.join(folder, "running.txt"),
                    "total": 10,
                })

                delete_menu = panel._transfer_context_menu(
                    "download-open")
                try:
                    delete_action = next(
                        action for action in delete_menu.actions()
                        if action.text() == "删除")
                    delete_action.trigger()
                finally:
                    delete_menu.deleteLater()
                self.assertEqual(
                    {record["transfer_id"] for record in panel.records},
                    {"download-clear", "upload-running"},
                )

                clear_menu = panel._transfer_context_menu(
                    "download-clear")
                try:
                    clear_action = next(
                        action for action in clear_menu.actions()
                        if action.text() == "清空")
                    clear_action.trigger()
                finally:
                    clear_menu.deleteLater()
                self.assertEqual(
                    [record["transfer_id"] for record in panel.records],
                    ["upload-running"],
                )

                running_menu = panel._transfer_context_menu(
                    "upload-running")
                try:
                    action_map = {
                        action.text(): action
                        for action in running_menu.actions()
                        if not action.isSeparator()
                    }
                    self.assertFalse(action_map["删除"].isEnabled())
                    self.assertFalse(action_map["清空"].isEnabled())
                finally:
                    running_menu.deleteLater()
            finally:
                panel.deleteLater()
                APP.processEvents()

    def test_file_toolbar_places_refresh_immediately_before_upload(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            APP.processEvents()
            browser = view.file_browser
            toolbar = browser.refresh_button.parentWidget()
            layout = toolbar.layout()
            self.assertEqual(layout.indexOf(browser.back_button), 0)
            self.assertEqual(layout.indexOf(browser.path_edit), 1)
            self.assertEqual(layout.indexOf(browser.refresh_button), 2)
            self.assertEqual(layout.indexOf(browser.upload_button), 3)
            self.assertEqual(browser.back_button.text(), "")
            self.assertFalse(browser.back_button.icon().isNull())
            self.assertEqual(browser.back_button.iconSize(), QSize(16, 16))
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_delete_button_sends_a_keyword_only_remove_request(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            APP.processEvents()
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[0]
            list_request = worker.requests[0][2]
            worker.request_finished.emit(list_request, [RemoteFileEntry(
                name="release.txt",
                path="/home/tester/release.txt",
                size=12,
                mode=0o100644,
                mtime=1,
                is_dir=False,
                is_symlink=False,
            )])
            APP.processEvents()
            browser.table.selectRow(0)
            with patch(
                "anhutoolbox.remote.sftp_panel.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Yes,
            ):
                browser.delete_button.click()

            operation, args, _request_id = worker.requests[-1]
            self.assertEqual(operation, "remove")
            self.assertEqual(
                args,
                ("/home/tester/release.txt", False),
            )
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_file_context_menu_and_double_click_use_the_editor(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            APP.processEvents()
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[0]
            list_request = worker.requests[0][2]
            worker.request_finished.emit(list_request, [RemoteFileEntry(
                name="app.conf",
                path="/home/tester/app.conf",
                size=12,
                mode=0o100644,
                mtime=1,
                is_dir=False,
                is_symlink=False,
            )])
            APP.processEvents()
            browser.table.selectRow(0)

            menu = browser._build_context_menu()
            try:
                texts = [
                    action.text()
                    for action in menu.actions()
                    if not action.isSeparator()
                ]
                self.assertIn("打开", texts)
                self.assertIn("编辑", texts)
                self.assertIn("复制路径", texts)
                self.assertIn("文件权限…", texts)
                self.assertIn("删除", texts)
            finally:
                menu.deleteLater()

            with patch(
                "anhutoolbox.remote.sftp_panel.RemoteFileEditorDialog"
            ) as dialog_class:
                browser._open_row(0, 0)
            dialog_class.assert_called_once()
            self.assertEqual(
                dialog_class.call_args.args,
                ("/home/tester/app.conf", "app.conf"),
            )
            dialog_class.return_value.exec.assert_called_once_with()

            with patch(
                "anhutoolbox.remote.sftp_panel.QInputDialog.getText",
                return_value=("640", True),
            ):
                browser._change_permissions()
            operation, args, _request_id = worker.requests[-1]
            self.assertEqual(operation, "chmod")
            self.assertEqual(
                args,
                ("/home/tester/app.conf", 0o640),
            )
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_file_editor_close_can_discard_after_save_failure(self):
        requests = _EditorRequests()
        dialog = RemoteFileEditorDialog(
            "/home/tester/app.conf",
            "app.conf",
            read_request=requests.read,
            write_request=requests.write,
            autosave_delay_ms=5000,
        )
        try:
            dialog.show()
            APP.processEvents()
            requests.reads[0][1]("listen=80")
            APP.processEvents()
            dialog.editor.setPlainText("listen=8080")
            dialog.close()
            APP.processEvents()
            self.assertTrue(dialog.isVisible())
            self.assertEqual(len(requests.writes), 1)
            with patch(
                "anhutoolbox.remote.file_editor.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Discard,
            ) as question:
                requests.writes[0][3]("SFTP 已断开")
                APP.processEvents()
                QTest.qWait(20)
            question.assert_called_once()
            self.assertFalse(dialog.isVisible())
        finally:
            dialog._accepted_close = True
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()

    def test_file_permissions_dialog_uses_entry_mode_as_initial_value(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            APP.processEvents()
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[0]
            list_request = worker.requests[0][2]
            worker.request_finished.emit(list_request, [RemoteFileEntry(
                name="app.conf",
                path="/home/tester/app.conf",
                size=12,
                mode=0o100640,
                mtime=1,
                is_dir=False,
                is_symlink=False,
            )])
            APP.processEvents()
            browser.table.selectRow(0)
            with patch(
                "anhutoolbox.remote.sftp_panel.QInputDialog.getText",
                return_value=("", False),
            ) as get_text:
                browser._change_permissions()
            get_text.assert_called_once()
            self.assertEqual(get_text.call_args.kwargs.get("text"), "640")
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_remote_file_editor_autosaves_and_waits_on_close(self):
        requests = _EditorRequests()
        dialog = RemoteFileEditorDialog(
            "/home/tester/app.conf",
            "app.conf",
            read_request=requests.read,
            write_request=requests.write,
            autosave_delay_ms=5000,
        )
        try:
            dialog.show()
            APP.processEvents()
            self.assertEqual(len(requests.reads), 1)
            requests.reads[0][1]("listen=80\r\nworker=2")
            APP.processEvents()
            self.assertEqual(
                dialog.editor.toPlainText(),
                "listen=80\nworker=2",
            )

            dialog.editor.setPlainText("listen=8080\nworker=4")
            dialog.close()
            APP.processEvents()
            self.assertTrue(dialog.isVisible())
            self.assertEqual(len(requests.writes), 1)
            self.assertEqual(
                requests.writes[0][1],
                "listen=8080\r\nworker=4",
            )

            requests.writes[0][2]({"size": 25})
            APP.processEvents()
            self.assertFalse(dialog.isVisible())
            self.assertIn("已保存", dialog.status_label.text())
        finally:
            dialog._accepted_close = True
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()

    def test_remote_file_editor_has_window_controls_and_header_toggle(self):
        requests = _EditorRequests()
        dialog = RemoteFileEditorDialog(
            "/home/tester/app.conf",
            "app.conf",
            read_request=requests.read,
            write_request=requests.write,
        )
        try:
            flags = dialog.windowFlags()
            self.assertTrue(
                flags & Qt.WindowType.WindowMinimizeButtonHint)
            self.assertTrue(
                flags & Qt.WindowType.WindowMaximizeButtonHint)

            dialog.show()
            APP.processEvents()
            self.assertFalse(dialog.isMaximized())
            QTest.mouseDClick(
                dialog,
                Qt.MouseButton.LeftButton,
                pos=QPoint(40, 20),
            )
            APP.processEvents()
            self.assertTrue(dialog.isMaximized())
            QTest.mouseDClick(
                dialog,
                Qt.MouseButton.LeftButton,
                pos=QPoint(40, 20),
            )
            APP.processEvents()
            self.assertFalse(dialog.isMaximized())
        finally:
            dialog._accepted_close = True
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()

    def test_monitor_panel_has_a_white_surface_without_internal_notes(self):
        panel = LinuxMonitorPanel(None, "host")
        try:
            panel.resize(900, 260)
            panel.show()
            APP.processEvents()
            image = panel.grab().toImage()
            self.assertEqual(image.pixelColor(2, 2).name(), "#ffffff")
            self.assertIsNone(
                panel.findChild(QObject, "remoteMonitorNote"))
        finally:
            panel.cleanup()
            panel.close()
            panel.deleteLater()
            APP.processEvents()

    def test_cleanup_keeps_store_open_while_auxiliary_worker_is_running(self):
        page = RemoteOperationsPage(
            self.temp.name,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_StubbornSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            host = page._store.create_host(RemoteHostInput(
                name="独立存储",
                hostname="stubborn.example.com",
                username="root",
                auth_type="agent",
            ))
            view = page.connect_host(host.id)
            view.content_tabs.setCurrentWidget(view.file_browser)
            APP.processEvents()
            worker = _StubbornSFTPWorker.instances[-1]

            self.assertFalse(page.cleanup())
            self.assertIn(worker, view.file_browser._closing_workers)
            self.assertEqual(page._store.get_host(host.id).name, "独立存储")

            worker.allow_stop = True
            self.assertTrue(page.cleanup())
        finally:
            page._store.close()
            page.deleteLater()
            APP.processEvents()

    def test_cleanup_tolerates_a_worker_deleted_before_final_shutdown(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            page._reload_hosts()
            page.connect_host(self.host.id)
            worker = _FakeWorker.instances[-1]
            worker.deleteLater()
            QCoreApplication.sendPostedEvents(
                None, QEvent.Type.DeferredDelete)
            APP.processEvents()

            self.assertTrue(page.cleanup())
            self.assertTrue(page.cleanup())
        finally:
            page.deleteLater()
            APP.processEvents()

    def test_inspector_refresh_tolerates_sidebar_panel_deleted_first(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            page.host_panel.deleteLater()
            QCoreApplication.sendPostedEvents(
                None, QEvent.Type.DeferredDelete)
            APP.processEvents()

            page._refresh_session_inspector()
            page._session_monitor_snapshot(None, None)
            self.assertTrue(page.cleanup())
        finally:
            page.deleteLater()
            APP.processEvents()

    def test_reconnecting_after_close_creates_a_fresh_session_view(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_StubbornSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            page._reload_hosts()
            first = page.connect_host(self.host.id)
            first.content_tabs.setCurrentWidget(first.file_browser)
            APP.processEvents()
            first_browser_worker = _StubbornSFTPWorker.instances[-1]

            page._close_session(0)
            APP.processEvents()
            self.assertNotIn(first.session_token, page._sessions)
            self.assertIn(first, page._detached_sessions)
            self.assertEqual(page._session_tabs.count(), 0)
            self.assertFalse(first_browser_worker.allow_stop)

            second = page.connect_host(self.host.id)
            APP.processEvents()
            self.assertIsNot(second, first)
            self.assertIn(second.session_token, page._sessions)
            self.assertEqual(page._session_tabs.count(), 1)
            self.assertIs(
                page._session_tabs.currentWidget(),
                second,
            )
            self.assertIs(
                page._workspace_stack.currentWidget(),
                page._session_tabs,
            )

            for worker in _StubbornSFTPWorker.instances:
                worker.allow_stop = True
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_download_target_uses_next_name_when_existing_file_is_locked(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, "货架导入模板 (3).xls")
            occupied_next = os.path.join(directory, "货架导入模板 (4).xls")
            with open(target, "wb") as stream:
                stream.write(b"old")
            with open(occupied_next, "wb") as stream:
                stream.write(b"another")
            browser = RemoteFileBrowser(None, "host")
            try:
                with (
                    patch.object(
                        browser,
                        "_target_is_writable",
                        return_value=False,
                    ),
                    patch.object(QMessageBox, "information") as information,
                ):
                    available = browser._usable_download_path(target)
                self.assertEqual(
                    available,
                    os.path.join(directory, "货架导入模板 (5).xls"),
                )
                self.assertTrue(information.called)

                browser._download_finished({"local_path": available})
                self.assertIn(
                    "货架导入模板 (5).xls",
                    browser.status_label.text(),
                )
            finally:
                browser.deleteLater()
                APP.processEvents()

    def test_selected_files_download_together_to_chosen_directory(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            APP.processEvents()
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[0]
            browser._loading_directory = False
            browser._navigation_request_id = None
            browser._populate([
                RemoteFileEntry(
                    name="alpha.txt",
                    path="/alpha.txt",
                    size=1,
                    mode=0o100644,
                    mtime=1,
                    is_dir=False,
                    is_symlink=False,
                ),
                RemoteFileEntry(
                    name="beta.txt",
                    path="/beta.txt",
                    size=2,
                    mode=0o100644,
                    mtime=1,
                    is_dir=False,
                    is_symlink=False,
                ),
            ])
            browser.table.setRangeSelected(
                QTableWidgetSelectionRange(0, 0, 1, 5), True)
            browser._sync_actions()
            APP.processEvents()

            self.assertTrue(browser.download_button.isEnabled())
            menu = browser._build_context_menu()
            try:
                action = next(
                    item for item in menu.actions()
                    if item.text() == "下载所选 2 项…"
                )
                self.assertTrue(action.isEnabled())
            finally:
                menu.deleteLater()

            with tempfile.TemporaryDirectory() as directory:
                existing = os.path.join(directory, "alpha.txt")
                with open(existing, "wb") as stream:
                    stream.write(b"existing")
                with (
                    patch(
                        "anhutoolbox.remote.sftp_panel."
                        "QFileDialog.getExistingDirectory",
                        return_value=directory,
                    ) as choose_directory,
                    patch.object(QMessageBox, "warning") as warning,
                ):
                    browser._download()
                    self.assertEqual(choose_directory.call_count, 1)
                    downloads = [
                        request for request in worker.requests
                        if request[0] == "download"
                    ]
                    self.assertEqual(len(downloads), 2)
                    local_names = {
                        os.path.basename(request[1][1])
                        for request in downloads
                    }
                    self.assertEqual(
                        local_names,
                        {"alpha (1).txt", "beta.txt"},
                    )
                    for _operation, _args, request_id in downloads:
                        worker.request_finished.emit(
                            request_id, {"size": 1})
                        APP.processEvents()

                self.assertFalse(warning.called)
                self.assertIn("2", browser.status_label.text())
                self.assertIsNone(browser._download_batch)
                self.assertTrue(browser.download_button.isEnabled())
                with open(existing, "rb") as stream:
                    self.assertEqual(stream.read(), b"existing")
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_batch_download_requires_files_only(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            APP.processEvents()
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[0]
            browser._loading_directory = False
            browser._navigation_request_id = None
            browser._populate([
                RemoteFileEntry(
                    name="logs",
                    path="/logs",
                    size=0,
                    mode=0o040755,
                    mtime=1,
                    is_dir=True,
                    is_symlink=False,
                ),
                RemoteFileEntry(
                    name="readme.txt",
                    path="/readme.txt",
                    size=2,
                    mode=0o100644,
                    mtime=1,
                    is_dir=False,
                    is_symlink=False,
                ),
            ])
            browser.table.setRangeSelected(
                QTableWidgetSelectionRange(0, 0, 1, 5), True)
            browser._sync_actions()
            APP.processEvents()

            self.assertFalse(browser.download_button.isEnabled())
            menu = browser._build_context_menu()
            try:
                action = next(
                    item for item in menu.actions()
                    if item.text() == "下载所选 2 项…"
                )
                self.assertFalse(action.isEnabled())
                self.assertIn("仅支持文件", action.toolTip())
            finally:
                menu.deleteLater()

            with patch(
                "anhutoolbox.remote.sftp_panel."
                "QFileDialog.getExistingDirectory",
            ) as choose_directory:
                browser._download()
            choose_directory.assert_not_called()
            self.assertIn("仅支持文件", browser.status_label.text())
            self.assertFalse([
                request for request in worker.requests
                if request[0] == "download"
            ])
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

    def test_batch_download_reports_one_summary_when_a_file_fails(self):
        page = RemoteOperationsPage(
            self.temp.name,
            store=self.store,
            worker_factory=_FakeWorker,
            sftp_worker_factory=_FakeSFTPWorker,
            monitor_worker_factory=_FakeMonitorWorker,
        )
        try:
            view = page.connect_host(self.host.id)
            APP.processEvents()
            browser = view.file_browser
            worker = _FakeSFTPWorker.instances[0]
            browser._loading_directory = False
            browser._navigation_request_id = None
            browser._populate([
                RemoteFileEntry(
                    name="alpha.txt",
                    path="/alpha.txt",
                    size=1,
                    mode=0o100644,
                    mtime=1,
                    is_dir=False,
                    is_symlink=False,
                ),
                RemoteFileEntry(
                    name="beta.txt",
                    path="/beta.txt",
                    size=2,
                    mode=0o100644,
                    mtime=1,
                    is_dir=False,
                    is_symlink=False,
                ),
            ])
            browser.table.setRangeSelected(
                QTableWidgetSelectionRange(0, 0, 1, 5), True)
            browser._sync_actions()
            APP.processEvents()

            with tempfile.TemporaryDirectory() as directory:
                with (
                    patch(
                        "anhutoolbox.remote.sftp_panel."
                        "QFileDialog.getExistingDirectory",
                        return_value=directory,
                    ),
                    patch.object(QMessageBox, "warning") as warning,
                ):
                    browser._download()
                    downloads = [
                        request for request in worker.requests
                        if request[0] == "download"
                    ]
                    self.assertEqual(len(downloads), 2)
                    worker.request_finished.emit(
                        downloads[0][2], {"size": 1})
                    worker.request_failed.emit(
                        downloads[1][2], "权限不足")
                    APP.processEvents()

                warning.assert_called_once()
                message = warning.call_args.args[2]
                self.assertIn("成功 1", message)
                self.assertIn("失败 1", message)
                self.assertIn("beta.txt", message)
                self.assertIn("权限不足", message)
                self.assertIsNone(browser._download_batch)
                self.assertTrue(browser.download_button.isEnabled())
        finally:
            page.cleanup()
            page.deleteLater()
            APP.processEvents()

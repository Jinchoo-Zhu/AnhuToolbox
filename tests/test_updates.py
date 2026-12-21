# -*- coding: utf-8 -*-
"""自动更新检查、下载和发布脚本测试。"""

import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from anhutoolbox.ui.about_dialog import AboutDialog
from anhutoolbox.app.main_window import (
    MainWindow, UPDATE_PENDING_RECHECK_INTERVAL_MS,
    UPDATE_RECHECK_INTERVAL_MS,
)
from anhutoolbox.ui.update_ui import (
    UpdateAvailableDialog, UpdateDownloadDialog,
)
from anhutoolbox.app.updates import (
    ReleaseInfo, UpdateCheckWorker, UpdateDownloadWorker,
    is_newer_version, parse_manifest, version_tuple,
)
import anhutoolbox.app.updates as updates
from anhutoolbox.core.version import (
    UPDATE_MANIFEST_URL, UPDATE_MANIFEST_URLS, __version__,
)
from create_update_manifest import build_manifest
import updater


APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]


class _DownloadHandler(BaseHTTPRequestHandler):
    payload = b"installer-bytes"

    def do_GET(self):
        if self.path.startswith("/missing"):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)

    def log_message(self, format, *args):
        pass


class _RangeDownloadHandler(BaseHTTPRequestHandler):
    payload = b"0123456789abcdef"
    calls = 0
    ranges = []

    def do_GET(self):
        type(self).calls += 1
        range_header = self.headers.get("Range")
        type(self).ranges.append(range_header)
        start = 0
        if range_header:
            start = int(range_header.split("=", 1)[1].split("-", 1)[0])
        body = self.payload[start:]
        self.send_response(206 if range_header else 200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(len(body)))
        if range_header:
            self.send_header(
                "Content-Range",
                "bytes {}-{}/{}".format(
                    start, len(self.payload) - 1, len(self.payload)),
            )
        self.end_headers()
        if type(self).calls == 1:
            self.wfile.write(body[:10])
            self.wfile.flush()
            self.close_connection = True
            return
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


class UpdateTests(unittest.TestCase):
    def test_header_keeps_settings_after_update_notice(self):
        release = ReleaseInfo(
            version="1.0.4",
            installer_url=(
                "https://mcsgzy.online:8443/anhutoolbox/"
                "releases/v1.0.4/AnhuToolbox_Setup_1.0.4.exe"
            ),
            sha256="d" * 64,
            size=1024,
        )
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window.resize(1600, 900)
                window.show()
                APP.processEvents()
                settings_before = window._btn_settings.mapTo(
                    window, QPoint(0, 0))
                window._on_update_available(release)
                APP.processEvents()
                settings_after = window._btn_settings.mapTo(
                    window, QPoint(0, 0))
                update_pos = window._btn_update_available.mapTo(
                    window, QPoint(0, 0))
                self.assertEqual(settings_before.x(), settings_after.x())
                self.assertLess(update_pos.x(), settings_after.x())
                self.assertFalse(hasattr(window, "_btn_about"))
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_about_dialog_contains_version_and_manual_check(self):
        dialog = AboutDialog()
        try:
            labels = [
                label.text() for label in dialog.findChildren(QLabel)
            ]
            self.assertTrue(any(
                f"当前版本：V{__version__}" == text for text in labels))
            self.assertTrue(dialog.status.isHidden())
            checked = []
            dialog.check_update_requested.connect(lambda: checked.append(1))
            dialog.check_button.click()
            self.assertEqual(checked, [1])
            self.assertEqual(dialog.status.text(), "正在检查更新...")
            self.assertFalse(dialog.status.isHidden())
        finally:
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()

    def test_about_dialog_toolbox_install_button_states(self):
        dialog = AboutDialog(toolbox_installed=False)
        requested = []
        dialog.install_toolbox_requested.connect(
            lambda: requested.append(1))
        try:
            self.assertTrue(dialog.toolbox_button.isEnabled())
            self.assertEqual(dialog.toolbox_button.text(), "安装工具箱")
            dialog.toolbox_button.click()
            self.assertEqual(requested, [1])
        finally:
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()

        installed = AboutDialog(toolbox_installed=True)
        try:
            self.assertFalse(installed.toolbox_button.isEnabled())
            self.assertEqual(
                installed.toolbox_button.text(), "已安装工具箱")
        finally:
            installed.close()
            installed.deleteLater()
            APP.processEvents()

    def test_about_dialog_updates_directly_from_update_button(self):
        release = ReleaseInfo(
            version="1.0.6",
            installer_url=(
                "https://mcsgzy.online:8443/anhutoolbox/"
                "releases/v1.0.6/AnhuToolbox_Setup_1.0.6.exe"
            ),
            sha256="d" * 64,
            size=1024,
        )
        dialog = AboutDialog()
        requested = []
        dialog.update_requested.connect(requested.append)
        try:
            dialog.set_update_available(release)
            self.assertEqual(
                dialog.check_button.text(), "更新到 V1.0.6")
            self.assertIn(
                "可直接在此处更新", dialog.status.text())
            dialog.check_button.click()
            self.assertEqual(requested, [release])
        finally:
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()

    def test_about_dialog_refresh_keeps_or_clears_stale_release(self):
        release = ReleaseInfo(
            version="1.0.6",
            installer_url=(
                "https://mcsgzy.online:8443/anhutoolbox/"
                "releases/v1.0.6/AnhuToolbox_Setup_1.0.6.exe"
            ),
            sha256="d" * 64,
            size=1024,
        )
        dialog = AboutDialog()
        try:
            dialog.set_update_available(release)
            dialog.set_refreshing()
            self.assertFalse(dialog.check_button.isEnabled())
            self.assertEqual(dialog.check_button.text(), "正在检查...")

            dialog.set_result("检查更新失败", error=True)
            self.assertTrue(dialog.check_button.isEnabled())
            self.assertEqual(
                dialog.check_button.text(), "更新到 V1.0.6")

            dialog.set_result("当前已是最新版本", clear_update=True)
            self.assertEqual(
                dialog.check_button.text(), "检查更新")
        finally:
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()

    def test_manifest_request_bypasses_http_cache(self):
        response = mock.MagicMock()
        response.iter_bytes.return_value = [b"{}"]
        context = mock.MagicMock()
        context.__enter__.return_value = response
        with mock.patch(
                "anhutoolbox.app.updates.httpx.stream",
                return_value=context) as stream:
            payload = updates._read_manifest(
                "https://example.com/latest.json?channel=stable")
        self.assertEqual(payload, b"{}")
        request_url = stream.call_args.args[1]
        parsed = urllib.parse.urlsplit(request_url)
        query = dict(urllib.parse.parse_qsl(parsed.query))
        self.assertEqual(query["channel"], "stable")
        self.assertTrue(query["_anhu_ts"].isdigit())
        headers = stream.call_args.kwargs["headers"]
        self.assertIn("no-cache", headers["Cache-Control"])
        self.assertEqual(headers["Pragma"], "no-cache")

    def test_update_prompt_explains_automatic_restart(self):
        release = ReleaseInfo(
            version="1.0.3",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v1.0.3/AnhuToolbox_Setup_1.0.3.exe"
            ),
            sha256="d" * 64,
            size=1024,
        )
        dialog = UpdateAvailableDialog(release)
        try:
            labels = [
                label.text() for label in dialog.findChildren(QLabel)
            ]
            buttons = [
                button.text() for button in dialog.findChildren(QPushButton)
            ]
            self.assertTrue(any(
                "安装完成后会自动重新启动" in text for text in labels))
            self.assertIn("暂不更新", buttons)
            self.assertIn("跳过此版本", buttons)
            self.assertIn("立即更新并重启", buttons)
        finally:
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()

    def test_download_dialog_can_continue_in_background(self):
        release = ReleaseInfo(
            version="1.0.3",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v1.0.3/AnhuToolbox_Setup_1.0.3.exe"
            ),
            sha256="f" * 64,
            size=1024,
        )
        worker = mock.MagicMock()
        worker.isRunning.return_value = False
        with mock.patch(
                "anhutoolbox.ui.update_ui.UpdateDownloadWorker",
                return_value=worker):
            dialog = UpdateDownloadDialog(release)
        backgrounded = []
        dialog.background_requested.connect(lambda: backgrounded.append(1))
        try:
            self.assertEqual(dialog.background_button.text(), "后台更新")
            self.assertIn(
                "#0078D4", dialog.background_button.styleSheet())
            dialog.show()
            APP.processEvents()
            dialog.background_button.clearFocus()
            APP.processEvents()
            image = dialog.background_button.grab().toImage()
            color = image.pixelColor(4, image.height() // 2)
            self.assertGreater(color.blue(), color.red())
            dialog.background_button.click()
            APP.processEvents()
            self.assertTrue(dialog.isHidden())
            self.assertEqual(backgrounded, [1])
        finally:
            dialog.reject()
            dialog.deleteLater()
            APP.processEvents()

    def test_main_window_keeps_modeless_download_and_restores_it(self):
        release = ReleaseInfo(
            version="9.9.9",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.9/AnhuToolbox_Setup_9.9.9.exe"
            ),
            sha256="a" * 64,
            size=100,
        )
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window._on_update_available(release, manual=True)
                prompt = mock.MagicMock()
                prompt.decision = "update"
                download = mock.MagicMock()
                download.release = release
                installer_path = str(Path(temp) / "update.exe")
                Path(installer_path).write_bytes(b"installer")
                download.download_path = installer_path
                with mock.patch(
                        "anhutoolbox.app.main_window.UpdateAvailableDialog",
                        return_value=prompt), mock.patch(
                        "anhutoolbox.app.main_window.UpdateDownloadDialog",
                        return_value=download):
                    window._prompt_for_update()
                self.assertIs(window._update_download_dialog, download)
                download.show.assert_called_once()
                window._on_update_backgrounded(release)
                self.assertEqual(
                    window._btn_update_available.text(),
                    "后台更新 V9.9.9")
                window._prompt_for_update()
                download.showNormal.assert_called_once()
                with mock.patch.object(
                        window, "_install_downloaded_update") as install:
                    with mock.patch(
                            "anhutoolbox.app.main_window.ask_yes_no",
                            return_value=True):
                        window._on_update_download_ready(download)
                install.assert_called_once_with(
                    release, installer_path)
                self.assertIsNone(window._update_download_dialog)
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_main_window_starts_update_from_about(self):
        release = ReleaseInfo(
            version="1.0.6",
            installer_url=(
                "https://mcsgzy.online:8443/anhutoolbox/"
                "releases/v1.0.6/AnhuToolbox_Setup_1.0.6.exe"
            ),
            sha256="d" * 64,
            size=1024,
        )
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                about = mock.MagicMock()
                window._about_dialog = about
                started = []
                with mock.patch.object(
                        window, "_start_update_download",
                        side_effect=lambda item: started.append(item)), \
                        mock.patch(
                            "anhutoolbox.app.main_window.QTimer.singleShot",
                            side_effect=lambda _delay, callback: callback()):
                    window._start_update_from_about(release)
                about.accept.assert_called_once()
                self.assertEqual(started, [release])
                self.assertEqual(window._pending_update, release)
            finally:
                window._about_dialog = None
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_main_window_refreshes_release_when_about_opens(self):
        release = ReleaseInfo(
            version="1.0.6",
            installer_url=(
                "https://mcsgzy.online:8443/anhutoolbox/"
                "releases/v1.0.6/AnhuToolbox_Setup_1.0.6.exe"
            ),
            sha256="d" * 64,
            size=1024,
        )
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window._pending_update = release
                with mock.patch(
                        "anhutoolbox.app.main_window.AboutDialog") as dialog_cls, \
                        mock.patch.object(
                            window, "_start_update_check",
                            return_value=True) as start_check:
                    dialog = dialog_cls.return_value
                    window._show_about()
                dialog.set_update_available.assert_called_once_with(release)
                dialog.set_refreshing.assert_called_once_with()
                start_check.assert_called_once_with(manual=False)
                self.assertIsNone(window._about_dialog)
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_update_prompt_checks_again_before_showing_dialog(self):
        old_release = ReleaseInfo(
            version="9.9.8",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.8/AnhuToolbox_Setup_9.9.8.exe"
            ),
            sha256="b" * 64,
            size=100,
        )
        new_release = ReleaseInfo(
            version="9.9.9",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.9/AnhuToolbox_Setup_9.9.9.exe"
            ),
            sha256="a" * 64,
            size=100,
        )
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window._pending_update = old_release
                with mock.patch.object(
                        window, "_start_update_check",
                        return_value=True) as start_check, mock.patch(
                            "anhutoolbox.app.main_window.UpdateAvailableDialog"
                        ) as prompt_cls:
                    window._prompt_for_update()
                start_check.assert_called_once_with(manual=False)
                prompt_cls.assert_not_called()
                self.assertTrue(window._update_prompt_after_check)
                self.assertEqual(
                    window._btn_update_available.text(),
                    "正在确认最新版本...")

                window._on_update_available(new_release)
                with mock.patch.object(
                        window, "_show_update_prompt") as show_prompt, \
                        mock.patch(
                            "anhutoolbox.app.main_window.QTimer.singleShot",
                            side_effect=lambda _delay, callback: callback()):
                    window._clear_update_check_worker()
                show_prompt.assert_called_once_with()
                self.assertEqual(
                    window._pending_update.version, new_release.version)
                self.assertFalse(window._update_prompt_after_check)
            finally:
                window._update_prompt_after_check = False
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_downloaded_update_waits_for_user_install_confirmation(self):
        release = ReleaseInfo(
            version="9.9.9",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.9/AnhuToolbox_Setup_9.9.9.exe"
            ),
            sha256="a" * 64,
            size=100,
        )
        with tempfile.TemporaryDirectory() as temp:
            installer_path = str(Path(temp) / "update.exe")
            Path(installer_path).write_bytes(b"installer")
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window._on_update_available(release, manual=True)
                download = mock.MagicMock()
                download.release = release
                download.download_path = installer_path
                window._update_download_dialog = download
                with mock.patch.object(
                        window, "_install_downloaded_update") as install, \
                        mock.patch(
                            "anhutoolbox.app.main_window.ask_yes_no",
                            return_value=False):
                    window._on_update_download_ready(download)
                install.assert_not_called()
                self.assertEqual(
                    window._downloaded_update,
                    (release, installer_path))
                self.assertEqual(
                    window._btn_update_available.text(),
                    "更新已下载，点击安装")
                with mock.patch.object(
                        window, "_install_downloaded_update") as install, \
                        mock.patch(
                            "anhutoolbox.app.main_window.ask_yes_no",
                            return_value=True):
                    window._prompt_for_update()
                install.assert_called_once_with(release, installer_path)
                self.assertIsNone(window._downloaded_update)
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_version_comparison_and_manifest_validation(self):
        self.assertEqual(version_tuple("v1.2.3"), (1, 2, 3))
        self.assertTrue(is_newer_version("1.0.1", "1.0.0"))
        self.assertFalse(is_newer_version("1.0.0", "1.0.0"))
        payload = {
            "version": "1.0.1",
            "installer_url": (
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v1.0.1/AnhuToolbox_Setup_1.0.1.exe"
            ),
            "sha256": "a" * 64,
            "size": 123,
            "notes": "fixes",
        }
        release = parse_manifest(payload)
        self.assertEqual(release.version, "1.0.1")
        server_release = parse_manifest({
            **payload,
            "installer_url": payload["installer_url"],
            "installer_urls": [
                (
                    "https://mcsgzy.online:8443/anhutoolbox/"
                    "releases/v1.0.1/AnhuToolbox_Setup_1.0.1.exe"
                ),
                (
                    "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                    "releases/download/v1.0.1/"
                    "AnhuToolbox_Setup_1.0.1.exe"
                ),
            ],
        })
        self.assertEqual(
            server_release.installer_url,
            "https://mcsgzy.online:8443/anhutoolbox/"
            "releases/v1.0.1/AnhuToolbox_Setup_1.0.1.exe",
        )
        self.assertEqual(len(server_release.download_urls), 2)
        self.assertEqual(
            server_release.download_urls[0],
            "https://mcsgzy.online:8443/anhutoolbox/"
            "releases/v1.0.1/AnhuToolbox_Setup_1.0.1.exe",
        )
        with self.assertRaises(ValueError):
            parse_manifest({
                **payload,
                "installer_urls": [
                    (
                        "https://mcsgzy.online:8443/anhutoolbox/"
                        "releases/v1.0.1/"
                        "AnhuToolbox_Setup_1.0.1.exe"
                    ),
                    (
                        "https://gy.example/"
                        "releases/v1.0.1/"
                        "AnhuToolbox_Setup_1.0.1.exe"
                    ),
                ],
            })
        with self.assertRaises(ValueError):
            parse_manifest({**payload, "installer_url": "http://evil.test/x.exe"})
        with self.assertRaises(ValueError):
            parse_manifest({
                **payload,
                "installer_url": (
                    "https://mcsgzy.online:443/anhutoolbox/"
                    "releases/v1.0.1/AnhuToolbox_Setup_1.0.1.exe"
                ),
            })
        with self.assertRaises(ValueError):
            parse_manifest({
                **payload,
                "installer_url": (
                    "https://mcsgzy.online:8443/anhutoolbox/"
                    "releases/../private.exe"
                ),
            })
        with self.assertRaises(ValueError):
            parse_manifest({**payload, "mandatory": "false"})

    def test_update_check_worker_uses_release_manifest(self):
        self.assertEqual(
            UPDATE_MANIFEST_URL,
            "https://mcsgzy.online:8443/anhutoolbox/updates/latest.json",
        )
        self.assertEqual(len(UPDATE_MANIFEST_URLS), 2)
        payload = json.dumps({
            "version": "1.0.1",
            "installer_url": (
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v1.0.1/AnhuToolbox_Setup_1.0.1.exe"
            ),
            "sha256": "b" * 64,
            "size": 456,
        }).encode("utf-8")
        worker = UpdateCheckWorker("1.0.0")
        found = []
        worker.available.connect(found.append)
        with mock.patch(
                "anhutoolbox.app.updates._read_manifest", return_value=payload):
            worker.run()
        self.assertEqual(found[0].version, "1.0.1")

    def test_update_check_worker_uses_highest_available_source(self):
        def manifest(version, filename):
            return json.dumps({
                "version": version,
                "installer_url": (
                    "https://mcsgzy.online:8443/anhutoolbox/"
                    f"releases/v{version}/{filename}"
                ),
                "sha256": "b" * 64,
                "size": 456,
            }).encode("utf-8")

        def read_manifest(url):
            if url == UPDATE_MANIFEST_URLS[0]:
                raise RuntimeError("server unavailable")
            if url == UPDATE_MANIFEST_URLS[1]:
                return manifest("1.0.4", "AnhuToolbox_Setup_1.0.4.exe")
            return manifest("1.0.3", "AnhuToolbox_Setup_1.0.3.exe")

        worker = UpdateCheckWorker("1.0.3")
        found = []
        worker.available.connect(found.append)
        with mock.patch(
                "anhutoolbox.app.updates._read_manifest",
                side_effect=read_manifest):
            worker.run()
        self.assertEqual(found[0].version, "1.0.4")

    def test_download_worker_verifies_hash_and_size(self):
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _DownloadHandler)
        thread = threading.Thread(
            target=server.serve_forever, daemon=True)
        thread.start()
        try:
            payload = _DownloadHandler.payload
            release = ReleaseInfo(
                version="1.0.1",
                installer_url="http://127.0.0.1:{}/setup.exe".format(
                    server.server_address[1]),
                sha256=hashlib.sha256(payload).hexdigest(),
                size=len(payload),
            )
            with tempfile.TemporaryDirectory() as temp:
                worker = UpdateDownloadWorker(release, temp)
                completed = []
                failed = []
                worker.completed.connect(completed.append)
                worker.failed.connect(failed.append)
                worker.start()
                self.assertTrue(worker.wait(5000))
                APP.processEvents()
                self.assertFalse(failed)
                self.assertTrue(completed)
                self.assertEqual(Path(completed[0]).read_bytes(), payload)
        finally:
            server.shutdown()
            server.server_close()

    def test_download_worker_falls_back_to_secondary_source(self):
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _DownloadHandler)
        thread = threading.Thread(
            target=server.serve_forever, daemon=True)
        thread.start()
        try:
            payload = _DownloadHandler.payload
            release = ReleaseInfo(
                version="1.0.4",
                installer_url="http://127.0.0.1:{}/missing".format(
                    server.server_address[1]),
                installer_urls=(
                    "http://127.0.0.1:{}/setup.exe".format(
                        server.server_address[1]),
                ),
                sha256=hashlib.sha256(payload).hexdigest(),
                size=len(payload),
            )
            with tempfile.TemporaryDirectory() as temp:
                worker = UpdateDownloadWorker(release, temp)
                completed = []
                failed = []
                worker.completed.connect(completed.append)
                worker.failed.connect(failed.append)
                worker.start()
                self.assertTrue(worker.wait(5000))
                APP.processEvents()
                self.assertFalse(failed)
                self.assertTrue(completed)
                self.assertEqual(Path(completed[0]).read_bytes(), payload)
        finally:
            server.shutdown()
            server.server_close()

    def test_download_worker_retries_transient_source_failure(self):
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _DownloadHandler)
        thread = threading.Thread(
            target=server.serve_forever, daemon=True)
        thread.start()
        try:
            payload = _DownloadHandler.payload
            release = ReleaseInfo(
                version="1.0.5",
                installer_url="http://127.0.0.1:{}/setup.exe".format(
                    server.server_address[1]),
                sha256=hashlib.sha256(payload).hexdigest(),
                size=len(payload),
            )
            with tempfile.TemporaryDirectory() as temp:
                worker = UpdateDownloadWorker(release, temp)
                completed = []
                failed = []
                attempts = []
                worker.completed.connect(completed.append)
                worker.failed.connect(failed.append)

                def download(_client, _url, part):
                    attempts.append(part)
                    if len(attempts) == 1:
                        raise RuntimeError("_ssl: unexpected EOF")
                    Path(part).write_bytes(payload)

                with mock.patch.object(
                        worker, "_download_from", side_effect=download):
                    worker.start()
                    self.assertTrue(worker.wait(5000))
                APP.processEvents()
                self.assertEqual(len(attempts), 2)
                self.assertFalse(failed)
                self.assertTrue(completed)
                self.assertEqual(Path(completed[0]).read_bytes(), payload)
        finally:
            server.shutdown()
            server.server_close()

    def test_download_worker_resumes_truncated_response(self):
        _RangeDownloadHandler.calls = 1
        _RangeDownloadHandler.ranges = []
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _RangeDownloadHandler)
        thread = threading.Thread(
            target=server.serve_forever, daemon=True)
        thread.start()
        try:
            payload = _RangeDownloadHandler.payload
            release = ReleaseInfo(
                version="1.0.5",
                installer_url="http://127.0.0.1:{}/setup.exe".format(
                    server.server_address[1]),
                sha256=hashlib.sha256(payload).hexdigest(),
                size=len(payload),
            )
            with tempfile.TemporaryDirectory() as temp:
                part = Path(temp) / "AnhuToolbox_Setup_1.0.5.exe.part"
                part.write_bytes(payload[:10])
                worker = UpdateDownloadWorker(release, temp)
                completed = []
                failed = []
                worker.completed.connect(completed.append)
                worker.failed.connect(failed.append)
                worker.start()
                self.assertTrue(worker.wait(5000))
                APP.processEvents()
                self.assertFalse(failed)
                self.assertTrue(completed)
                self.assertEqual(Path(completed[0]).read_bytes(), payload)
                self.assertEqual(
                    _RangeDownloadHandler.ranges, ["bytes=10-"])
        finally:
            server.shutdown()
            server.server_close()

    def test_download_worker_reuses_valid_cached_installer(self):
        payload = _DownloadHandler.payload
        release = ReleaseInfo(
            version="1.0.6",
            installer_url="http://127.0.0.1/setup.exe",
            sha256=hashlib.sha256(payload).hexdigest(),
            size=len(payload),
        )
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "AnhuToolbox_Setup_1.0.6.exe"
            target.write_bytes(payload)
            worker = UpdateDownloadWorker(release, temp)
            completed = []
            failed = []
            worker.completed.connect(completed.append)
            worker.failed.connect(failed.append)
            with mock.patch.object(
                    worker, "_download_from") as download:
                worker.start()
                self.assertTrue(worker.wait(5000))
            APP.processEvents()
            download.assert_not_called()
            self.assertFalse(failed)
            self.assertEqual(completed, [str(target)])

    def test_release_manifest_builder_and_updater_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            installer = (
                Path(temp) / f"AnhuToolbox_Setup_{__version__}.exe")
            installer.write_bytes(b"signed-installer-placeholder")
            manifest = build_manifest(
                ROOT, installer, __version__, "release notes")
            self.assertEqual(manifest["size"], installer.stat().st_size)
            self.assertEqual(
                updater.sha256_file(installer), manifest["sha256"])
            self.assertEqual(
                manifest["installer_url"],
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                f"releases/download/v{__version__}/"
                f"AnhuToolbox_Setup_{__version__}.exe",
            )
            self.assertEqual(len(manifest["installer_urls"]), 2)
            self.assertTrue(manifest["installer_urls"][0].startswith(
                "https://mcsgzy.online:8443/anhutoolbox/releases/"))
            self.assertIn(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/",
                manifest["installer_urls"][1],
            )

    def test_updater_restarts_application_after_install(self):
        with tempfile.TemporaryDirectory() as temp:
            installer = Path(temp) / "update.exe"
            installer.write_bytes(b"installer")
            app_path = str(Path(temp) / "Anhu百宝箱.exe")
            log_path = str(Path(temp) / "updater logs" / "updater.log")
            argv = [
                "AnhuUpdater.exe",
                "--pid", "123",
                "--installer", str(installer),
                "--sha256", "a" * 64,
                "--app", app_path,
                "--log", log_path,
                "--merge-tasks", "installtoolbox",
            ]
            with mock.patch.object(sys, "argv", argv), mock.patch.object(
                    updater, "wait_for_process", return_value=True), \
                    mock.patch.object(
                        updater, "sha256_file", return_value="a" * 64), \
                    mock.patch.object(
                        updater.logging, "basicConfig"), \
                    mock.patch.object(
                        updater.subprocess, "run") as run_installer, \
                    mock.patch.object(
                        updater, "start_application",
                        return_value=True) as start_application:
                run_installer.return_value.returncode = 0
                self.assertEqual(updater.main(), 0)
            start_application.assert_called_once_with(app_path)
            self.assertIn(
                "/MERGETASKS=installtoolbox",
                run_installer.call_args.args[0],
            )
            installer_args = run_installer.call_args.args[0]
            self.assertIn(
                "/FORCECLOSEAPPLICATIONS", installer_args)
            self.assertIn(
                "/LOGCLOSEAPPLICATIONS", installer_args)
            expected_installer_log = str(
                Path(log_path).with_name("installer.log"))
            self.assertIn(
                "/LOG={}".format(expected_installer_log),
                installer_args,
            )
            self.assertFalse(any(
                '"' in argument for argument in installer_args))
            command_line = updater.subprocess.list2cmdline(installer_args)
            self.assertIn(
                '"/LOG={}"'.format(expected_installer_log),
                command_line,
            )
            self.assertNotIn('\\"', command_line)

    def test_updater_returns_failure_when_installer_aborts(self):
        with tempfile.TemporaryDirectory() as temp:
            installer = Path(temp) / "update.exe"
            installer.write_bytes(b"installer")
            app_path = str(Path(temp) / "Anhu百宝箱.exe")
            log_path = str(Path(temp) / "updater.log")
            argv = [
                "AnhuUpdater.exe",
                "--pid", "123",
                "--installer", str(installer),
                "--sha256", "a" * 64,
                "--app", app_path,
                "--log", log_path,
            ]
            with mock.patch.object(sys, "argv", argv), mock.patch.object(
                    updater, "wait_for_process", return_value=True), \
                    mock.patch.object(
                        updater, "sha256_file", return_value="a" * 64), \
                    mock.patch.object(
                        updater.logging, "basicConfig"), \
                    mock.patch.object(
                        updater.subprocess, "run") as run_installer, \
                    mock.patch.object(
                        updater, "start_application",
                        return_value=True) as start_application:
                run_installer.return_value.returncode = 5
                self.assertEqual(updater.main(), 1)
            start_application.assert_called_once_with(app_path)
            self.assertTrue(installer.exists())

    def test_downloaded_toolbox_uses_installer_task(self):
        release = ReleaseInfo(
            version="1.0.5",
            installer_url=(
                "https://mcsgzy.online:8443/anhutoolbox/"
                "releases/v1.0.5/AnhuToolbox_Setup_1.0.5.exe"
            ),
            sha256="a" * 64,
            size=100,
        )
        with tempfile.TemporaryDirectory() as temp:
            installer_path = str(Path(temp) / "setup.exe")
            Path(installer_path).write_bytes(b"installer")
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                with mock.patch(
                        "anhutoolbox.app.main_window.launch_updater") as launch, \
                        mock.patch.object(
                            window, "_save_current_project"), \
                        mock.patch.object(window, "_save_global"), \
                        mock.patch.object(window, "close"):
                    window._install_downloaded_toolbox(
                        release, installer_path)
                launch.assert_called_once_with(
                    os.path.dirname(os.path.abspath(sys.executable)),
                    os.path.abspath(sys.executable),
                    installer_path,
                    release,
                    merge_tasks="installtoolbox",
                )
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_packaging_contains_updater_and_close_applications(self):
        updater_spec = (ROOT / "AnhuUpdater.spec").read_text(encoding="utf-8")
        installer = (ROOT / "installer.iss").read_text(encoding="utf-8")
        self.assertIn("name='AnhuUpdater'", updater_spec)
        self.assertIn("AnhuUpdater.exe", installer)
        self.assertIn("CloseApplications=yes", installer)
        self.assertIn("comparetimestamp", installer)
        self.assertIn("AnhuToolbox_Setup_{#MyAppVersion}", installer)

    def test_silent_installer_force_closes_legacy_application_instances(self):
        installer = (ROOT / "installer.iss").read_text(encoding="utf-8")
        self.assertIn(
            "function PrepareToInstall(var NeedsRestart: Boolean): String;",
            installer,
        )
        self.assertIn("if not WizardSilent() then", installer)
        self.assertIn(
            "TaskKill := ExpandConstant('{sys}\\taskkill.exe');",
            installer,
        )
        self.assertIn(
            "'/F /T /IM \"' + ExpandConstant('{#MyAppExeName}') + '\"'",
            installer,
        )
        self.assertIn(
            "ewWaitUntilTerminated, ResultCode)",
            installer,
        )
        self.assertIn(
            "if (ResultCode <> 0) and (ResultCode <> 128) then",
            installer,
        )

    def test_uninstaller_prompts_and_force_closes_running_application(self):
        installer = (ROOT / "installer.iss").read_text(encoding="utf-8")
        self.assertIn(
            "function ApplicationExecutableIsRunning(): Boolean;",
            installer,
        )
        self.assertIn(
            "function StopApplicationExecutable(): Boolean;",
            installer,
        )
        self.assertIn("function InitializeUninstall(): Boolean;", installer)
        self.assertIn("if not UninstallSilent() then", installer)
        self.assertIn("点击“是”将强制关闭所有百宝箱实例并继续卸载", installer)
        self.assertIn(
            "'/F /T /IM \"' + ExpandConstant('{#MyAppExeName}') + '\"'",
            installer,
        )
        self.assertIn(
            "if not ApplicationExecutableIsRunning() then",
            installer,
        )
        self.assertIn("if ResultCode <> 0 then", installer)
        self.assertIn("DelTree(ExpandConstant('{app}\\log')", installer)
        self.assertIn(
            "DeleteFile(ExpandConstant('{app}\\tools\\tools.user.json'));",
            installer,
        )

    def test_skip_version_is_persisted(self):
        release = ReleaseInfo(
            version="9.9.9",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.9/AnhuToolbox_Setup_9.9.9.exe"
            ),
            sha256="c" * 64,
            size=100,
        )
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window._extra_tabs_timer.stop()
                window._on_update_available(release)
                self.assertFalse(window._btn_update_available.isHidden())
                self.assertEqual(
                    window._btn_update_available.text(),
                    "发现新版本 V9.9.9")
                dialog = mock.MagicMock()
                dialog.decision = "skip"
                with mock.patch(
                        "anhutoolbox.app.main_window.UpdateAvailableDialog",
                        return_value=dialog):
                    window._btn_update_available.click()
                settings = json.loads(
                    (Path(temp) / "data" / "settings.json").read_text(
                        encoding="utf-8"))
                self.assertEqual(
                    settings["update_skipped_version"], "9.9.9")
                self.assertTrue(window._btn_update_available.isHidden())
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_update_runs_after_launch_and_periodically_while_open(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                self.assertTrue(window._update_initial_timer.isActive())
                self.assertTrue(window._update_check_timer.isActive())
                self.assertEqual(
                    window._update_check_timer.interval(),
                    UPDATE_RECHECK_INTERVAL_MS)
                self.assertFalse(window._update_check_timer.isSingleShot())
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_pending_update_uses_faster_recheck_interval(self):
        release = ReleaseInfo(
            version="9.9.9",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.9/AnhuToolbox_Setup_9.9.9.exe"
            ),
            sha256="d" * 64,
            size=100,
        )
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window._on_update_available(release)
                self.assertEqual(
                    window._update_check_timer.interval(),
                    UPDATE_PENDING_RECHECK_INTERVAL_MS)
                self.assertTrue(window._update_check_timer.isActive())

                window._on_update_up_to_date()
                self.assertEqual(
                    window._update_check_timer.interval(),
                    UPDATE_RECHECK_INTERVAL_MS)
                self.assertTrue(window._update_check_timer.isActive())
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_newer_pending_release_replaces_previous_version(self):
        old_release = ReleaseInfo(
            version="9.9.8",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.8/AnhuToolbox_Setup_9.9.8.exe"
            ),
            sha256="b" * 64,
            size=100,
        )
        new_release = ReleaseInfo(
            version="9.9.9",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.9/AnhuToolbox_Setup_9.9.9.exe"
            ),
            sha256="a" * 64,
            size=100,
        )
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window._on_update_available(old_release)
                self.assertEqual(window._pending_update, old_release)
                self.assertEqual(
                    window._update_check_timer.interval(),
                    UPDATE_PENDING_RECHECK_INTERVAL_MS)

                window._on_update_available(new_release)
                self.assertEqual(window._pending_update, new_release)
                self.assertEqual(
                    window._btn_update_available.text(),
                    "发现新版本 V9.9.9")
                self.assertEqual(
                    window._update_check_timer.interval(),
                    UPDATE_PENDING_RECHECK_INTERVAL_MS)
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_update_prompt_downloads_newer_release_found_while_open(self):
        old_release = ReleaseInfo(
            version="9.9.8",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.8/AnhuToolbox_Setup_9.9.8.exe"
            ),
            sha256="b" * 64,
            size=100,
        )
        new_release = ReleaseInfo(
            version="9.9.9",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.9/AnhuToolbox_Setup_9.9.9.exe"
            ),
            sha256="a" * 64,
            size=100,
        )
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window._pending_update = old_release
                with mock.patch(
                        "anhutoolbox.app.main_window.UpdateAvailableDialog"
                ) as prompt_cls, mock.patch.object(
                        window, "_start_update_download") as start_download:
                    dialog = prompt_cls.return_value
                    dialog.decision = "update"
                    dialog.exec.side_effect = (
                        lambda: window._on_update_available(new_release))
                    window._show_update_prompt()

                start_download.assert_called_once_with(new_release)
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_newer_release_replaces_downloaded_update_waiting_to_install(self):
        old_release = ReleaseInfo(
            version="9.9.8",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.8/AnhuToolbox_Setup_9.9.8.exe"
            ),
            sha256="b" * 64,
            size=100,
        )
        new_release = ReleaseInfo(
            version="9.9.9",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.9/AnhuToolbox_Setup_9.9.9.exe"
            ),
            sha256="a" * 64,
            size=100,
        )
        with tempfile.TemporaryDirectory() as temp:
            installer_path = Path(temp) / "AnhuToolbox_Setup_9.9.8.exe"
            installer_path.write_bytes(b"installer")
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window._pending_update = old_release
                window._downloaded_update = (
                    old_release, str(installer_path))
                window._on_update_available(new_release)

                self.assertIsNone(window._downloaded_update)
                self.assertFalse(installer_path.exists())
                self.assertEqual(window._pending_update, new_release)
                self.assertEqual(
                    window._btn_update_available.text(),
                    "发现新版本 V9.9.9")
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_redetected_downloaded_release_keeps_ready_state(self):
        release = ReleaseInfo(
            version="9.9.9",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.9/AnhuToolbox_Setup_9.9.9.exe"
            ),
            sha256="a" * 64,
            size=100,
        )
        with tempfile.TemporaryDirectory() as temp:
            installer_path = Path(temp) / "AnhuToolbox_Setup_9.9.9.exe"
            installer_path.write_bytes(b"installer")
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                downloaded = (release, str(installer_path))
                window._downloaded_update = downloaded
                window._on_update_available(release)

                self.assertEqual(window._downloaded_update, downloaded)
                self.assertTrue(installer_path.exists())
                self.assertEqual(window._pending_update, release)
                self.assertEqual(
                    window._btn_update_available.text(),
                    "更新已下载，点击安装")
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_manual_update_check_bypasses_skipped_version(self):
        release = ReleaseInfo(
            version="9.9.9",
            installer_url=(
                "https://github.com/Jinchoo-Zhu/AnhuToolbox/"
                "releases/download/v9.9.9/AnhuToolbox_Setup_9.9.9.exe"
            ),
            sha256="e" * 64,
            size=100,
        )
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                with mock.patch(
                        "anhutoolbox.app.main_window.cfg.get",
                        return_value="9.9.9"):
                    window._on_update_available(release)
                self.assertTrue(window._btn_update_available.isHidden())
                window._on_update_available(release, manual=True)
                self.assertFalse(window._btn_update_available.isHidden())
                self.assertIn(
                    "请点击顶部提示查看",
                    window.status_bar.currentMessage(),
                )
                self.assertFalse(
                    window._info_bar.isAncestorOf(
                        window._btn_update_available))
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_manual_check_reports_latest_and_failed_states(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.toolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                with mock.patch.object(
                        window, "_start_update_check") as start_check:
                    window._manual_check_update()
                start_check.assert_called_once_with(manual=True)
                window._on_update_up_to_date(manual=True)
                self.assertEqual(
                    window.status_bar.currentMessage(),
                    "当前已是最新版本",
                )
                window._on_update_check_failed("network", manual=True)
                self.assertIn(
                    "检查更新失败",
                    window.status_bar.currentMessage(),
                )
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_update_cache_cleanup_preserves_downloaded_update(self):
        with tempfile.TemporaryDirectory() as temp:
            downloaded = Path(temp) / "AnhuToolbox_Setup_9.9.9.exe"
            stale = Path(temp) / "AnhuToolbox_Setup_old.exe"
            downloaded.write_bytes(b"downloaded")
            stale.write_bytes(b"stale")
            os.utime(downloaded, (0, 0))
            os.utime(stale, (0, 0))

            with mock.patch.object(
                    updates, "update_cache_dir", return_value=temp):
                updates.cleanup_update_cache((str(downloaded),))

            self.assertTrue(downloaded.exists())
            self.assertFalse(stale.exists())


if __name__ == "__main__":
    unittest.main()

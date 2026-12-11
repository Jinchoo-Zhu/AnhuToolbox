# -*- coding: utf-8 -*-
"""Strict SFTP worker tests against a local AsyncSSH server."""

import asyncio
import base64
import os
import stat
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import asyncssh
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from anhutoolbox.remote.sftp import (
    RemoteFileEntry,
    RemoteSFTPError,
    SFTPWorker,
    _parse_owner_maps,
)
from anhutoolbox.remote.store import RemoteHostInput, RemoteHostStore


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


class _TestSSHServer(asyncssh.SSHServer):
    def begin_auth(self, username):
        return True

    def password_auth_supported(self):
        return True

    def validate_password(self, username, password):
        return username == "tester" and password == "secret"


class _BlockingRemoteFile:
    def __init__(self, mode):
        self.mode = mode
        self.blocked = asyncio.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _traceback):
        return False

    async def write(self, _data):
        self.blocked.set()
        await asyncio.sleep(60)

    async def read(self, _size):
        self.blocked.set()
        await asyncio.sleep(60)


class _BlockingSFTP:
    def __init__(self, *, download=False):
        self.download = download
        self.opened_path = ""
        self.removed = []
        self.file = _BlockingRemoteFile("rb" if download else "wb")

    def open(self, path, mode):
        self.opened_path = path
        self.file.mode = mode
        return self.file

    async def remove(self, path):
        self.removed.append(path)

    async def stat(self, _path):
        return SimpleNamespace(
            size=1024,
            permissions=stat.S_IFREG | 0o644,
        )


class _FailedInstallSFTP:
    def __init__(self):
        self.renames = []
        self.removed = []

    async def lstat(self, path):
        return SimpleNamespace(filename=path)

    async def rename(self, source, destination):
        self.renames.append((source, destination))
        if source.endswith(".tmp"):
            raise OSError("simulated install failure")

    async def remove(self, path):
        self.removed.append(path)


class _SmallRemoteFile:
    def __init__(self, payload):
        self.payload = payload
        self.offset = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _traceback):
        return False

    async def read(self, size):
        chunk = self.payload[self.offset:self.offset + size]
        self.offset += len(chunk)
        return chunk


class _SmallRemoteSFTP:
    def __init__(self, payload):
        self.payload = payload

    async def stat(self, _path):
        return SimpleNamespace(
            size=len(self.payload),
            permissions=stat.S_IFREG | 0o644,
        )

    def open(self, _path, _mode):
        return _SmallRemoteFile(self.payload)


class _LocalSFTPServer:
    def __init__(self, root):
        self.root = root
        self.host_key = asyncssh.generate_private_key("ssh-ed25519")
        self.port = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._error = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()
        if not self._ready.wait(10):
            raise RuntimeError("本地 SFTP 测试服务器启动超时")
        if self._error is not None:
            raise self._error
        return self

    def close(self):
        self._stop.set()
        self._thread.join(timeout=10)
        if self._thread.is_alive():
            raise RuntimeError("本地 SFTP 测试服务器未关闭")

    def _run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._serve())
        except Exception as exc:
            self._error = exc
        finally:
            asyncio.set_event_loop(None)
            loop.close()
            self._ready.set()

    async def _serve(self):
        def sftp_factory(channel):
            return asyncssh.SFTPServer(channel, chroot=self.root)

        listener = await asyncssh.listen(
            "127.0.0.1",
            0,
            server_host_keys=[self.host_key],
            server_factory=_TestSSHServer,
            sftp_factory=sftp_factory,
            encoding=None,
        )
        self.port = listener.get_port()
        self._ready.set()
        try:
            while not self._stop.is_set():
                await asyncio.sleep(0.02)
        finally:
            listener.close()
            await listener.wait_closed()


class RemoteSFTPWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.temp.name, "remote-root")
        os.makedirs(self.root)
        self.store = RemoteHostStore(
            os.path.join(self.temp.name, "remote", "hosts.db"),
            secret_protector=_FakeProtector(),
        )
        self.server = _LocalSFTPServer(self.root).start()
        self.host = self.store.create_host(RemoteHostInput(
            name="SFTP 测试",
            hostname="127.0.0.1",
            port=self.server.port,
            username="tester",
            password="secret",
        ))
        self.worker = None

    def tearDown(self):
        if self.worker is not None and self.worker.isRunning():
            self.worker.force_stop()
            self.worker.wait(5000)
        self.server.close()
        self.store.close()
        self.temp.cleanup()

    def _trust_server_key(self):
        key = self.server.host_key
        self.store.trust_host_key(
            "127.0.0.1",
            self.server.port,
            key.algorithm,
            key.export_public_key("openssh").decode("ascii"),
            key.get_fingerprint("sha256"),
        )

    def _worker(self):
        self.worker = SFTPWorker(
            self.store,
            self.host.id,
            connect_timeout=20,
            login_timeout=20,
        )
        return self.worker

    @staticmethod
    def _wait_for(spy, timeout=45):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            APP.processEvents()
            if spy.count():
                return True
            QTest.qWait(20)
        APP.processEvents()
        return bool(spy.count())

    @staticmethod
    def _wait_request(spy, request_id, timeout=45):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            APP.processEvents()
            for index in range(spy.count()):
                values = spy.at(index)
                last = values
                if values[0] == request_id:
                    return values[1]
            QTest.qWait(20)
        raise AssertionError(
            "SFTP request {} did not finish: {}".format(request_id, last))

    def test_unknown_host_key_is_rejected_before_sftp_authentication(self):
        worker = self._worker()
        required = QSignalSpy(worker.host_key_required)
        errors = QSignalSpy(worker.error_occurred)
        worker.start()
        self.assertTrue(self._wait_for(required))
        self.assertEqual(errors.count(), 0)
        candidate = required.at(0)[0]
        self.assertEqual(candidate.port, self.server.port)
        self.assertTrue(worker.wait(5000))

    def test_force_stop_before_thread_start_never_connects(self):
        worker = self._worker()
        worker.force_stop()
        connector = AsyncMock()
        with patch(
            "anhutoolbox.remote.sftp.open_strict_connection",
            connector,
        ):
            worker.start()
            self.assertTrue(worker.wait(5000))
        connector.assert_not_awaited()

    def test_owner_maps_resolve_unix_users_and_fall_back_to_numeric_ids(self):
        users, groups = _parse_owner_maps(
            "root:x:0:0:root:/root:/bin/bash\n"
            "alice:x:1000:1001:Alice:/home/alice:/bin/sh\n",
            "root:x:0:\n"
            "developers:x:1001:alice\n",
        )

        known = RemoteFileEntry(
            name="known.txt",
            path="./known.txt",
            size=1,
            mode=stat.S_IFREG | 0o644,
            mtime=1,
            is_dir=False,
            is_symlink=False,
            uid=1000,
            gid=1001,
            user=users.get(1000, ""),
            group=groups.get(1001, ""),
        )
        unknown = RemoteFileEntry(
            name="unknown.txt",
            path="./unknown.txt",
            size=1,
            mode=stat.S_IFREG | 0o600,
            mtime=1,
            is_dir=False,
            is_symlink=False,
            uid=4242,
            gid=4343,
        )

        self.assertEqual(known.owner, "alice:developers")
        self.assertEqual(unknown.owner, "4242:4343")

    def test_file_operations_transfer_and_cleanup(self):
        self._trust_server_key()
        worker = self._worker()
        connected = QSignalSpy(worker.connected)
        finished = QSignalSpy(worker.request_finished)
        failed = QSignalSpy(worker.request_failed)
        worker.start()
        self.assertTrue(self._wait_for(connected))
        details = connected.at(0)[0]
        self.assertTrue(str(details.get("home_path") or "").startswith("/"))

        write_id = worker.write_text("hello.txt", "你好 SFTP")
        result = self._wait_request(finished, write_id)
        self.assertEqual(result["size"], len("你好 SFTP".encode("utf-8")))
        self.assertEqual(failed.count(), 0)

        listing = self._wait_request(
            finished, worker.listdir("."))
        listed_file = next(
            item for item in listing if item.name == "hello.txt")
        self.assertGreaterEqual(listed_file.uid, 0)
        self.assertGreaterEqual(listed_file.gid, 0)
        self.assertIn(":", listed_file.owner)

        entry = self._wait_request(
            finished, worker.stat("hello.txt"))
        self.assertFalse(entry.is_dir)
        self.assertEqual(entry.size, len("你好 SFTP".encode("utf-8")))
        self.assertEqual(
            self._wait_request(finished, worker.read_text("hello.txt")),
            "你好 SFTP",
        )
        self.assertIsNone(self._wait_request(
            finished, worker.stat_optional("missing.txt")))

        self._wait_request(
            finished, worker.write_text("hello.txt", "replacement"))
        self.assertEqual(
            self._wait_request(finished, worker.read_text("hello.txt")),
            "replacement",
        )

        self._wait_request(finished, worker.mkdir("folder", 0o750))
        self._wait_request(
            finished, worker.rename("hello.txt", "folder/hello.txt"))
        renamed = self._wait_request(
            finished, worker.stat("folder/hello.txt"))
        self.assertTrue(stat.S_ISREG(renamed.mode))

        local_upload = os.path.join(self.temp.name, "upload.bin")
        with open(local_upload, "wb") as stream:
            stream.write(b"x" * (600 * 1024))
        upload_result = self._wait_request(
            finished,
            worker.upload(local_upload, "folder/upload.bin"),
        )
        self.assertEqual(upload_result["size"], 600 * 1024)

        local_download = os.path.join(self.temp.name, "download.bin")
        download_result = self._wait_request(
            finished,
            worker.download("folder/upload.bin", local_download),
        )
        self.assertEqual(download_result["size"], 600 * 1024)
        with open(local_download, "rb") as stream:
            self.assertEqual(stream.read(), b"x" * (600 * 1024))

        self._wait_request(finished, worker.chmod("folder/hello.txt", 0o444))
        read_only_entry = self._wait_request(
            finished, worker.stat("folder/hello.txt"))
        self.assertFalse(read_only_entry.mode & stat.S_IWUSR)
        self._wait_request(finished, worker.chmod("folder/hello.txt", 0o600))
        writable_entry = self._wait_request(
            finished, worker.stat("folder/hello.txt"))
        self.assertTrue(writable_entry.mode & stat.S_IWUSR)
        self._wait_request(
            finished, worker.remove("folder/hello.txt", is_dir=False))
        self._wait_request(
            finished, worker.remove("folder/upload.bin", is_dir=False))
        self._wait_request(finished, worker.remove("folder", is_dir=True))
        self.assertEqual(failed.count(), 0)

        worker.request_disconnect()
        self.assertTrue(worker.wait(5000))

    def test_cancelled_upload_and_download_remove_partial_files(self):
        with tempfile.TemporaryDirectory() as directory:
            local_upload = os.path.join(directory, "upload.bin")
            with open(local_upload, "wb") as stream:
                stream.write(b"x" * 1024)
            upload_sftp = _BlockingSFTP()
            upload_worker = SFTPWorker(self.store, self.host.id)
            upload_worker._sftp = upload_sftp

            async def cancel_upload():
                task = asyncio.create_task(upload_worker._op_upload(
                    "upload",
                    local_path=local_upload,
                    remote_path="/tmp/upload.bin",
                ))
                await upload_sftp.file.blocked.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

            asyncio.run(cancel_upload())
            self.assertEqual(len(upload_sftp.removed), 1)
            self.assertTrue(upload_sftp.removed[0].endswith(".tmp"))

            local_download = os.path.join(directory, "download.bin")
            download_sftp = _BlockingSFTP(download=True)
            download_worker = SFTPWorker(self.store, self.host.id)
            download_worker._sftp = download_sftp

            async def cancel_download():
                task = asyncio.create_task(download_worker._op_download(
                    "download",
                    remote_path="/tmp/download.bin",
                    local_path=local_download,
                ))
                await download_sftp.file.blocked.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

            asyncio.run(cancel_download())
            self.assertFalse(os.path.exists(local_download))
            self.assertFalse(any(
                name.startswith(".download.bin.anhu-")
                for name in os.listdir(directory)))

    def test_download_permission_error_is_actionable_and_cleans_partial_file(self):
        with tempfile.TemporaryDirectory() as directory:
            local_download = os.path.join(directory, "locked.xls")
            worker = SFTPWorker(self.store, self.host.id)
            worker._sftp = _SmallRemoteSFTP(b"spreadsheet")

            with patch(
                "anhutoolbox.remote.sftp.os.replace",
                side_effect=PermissionError(13, "denied"),
            ):
                with self.assertRaises(RemoteSFTPError) as context:
                    asyncio.run(worker._op_download(
                        "download",
                        remote_path="/tmp/locked.xls",
                        local_path=local_download,
                    ))

            message = str(context.exception)
            self.assertIn("目标文件“locked.xls”无法覆盖", message)
            self.assertIn("正被其他程序占用", message)
            self.assertFalse(os.path.exists(local_download))
            self.assertFalse(any(
                name.startswith(".locked.xls.anhu-")
                for name in os.listdir(directory)))

    def test_failed_atomic_replace_restores_the_existing_remote_file(self):
        worker = SFTPWorker(self.store, self.host.id)
        sftp = _FailedInstallSFTP()
        worker._sftp = sftp

        async def replace():
            with self.assertRaisesRegex(OSError, "simulated install failure"):
                await worker._replace_remote_file(
                    "/tmp/.report.txt.anhu-123.tmp",
                    "/tmp/report.txt",
                )

        asyncio.run(replace())
        self.assertEqual(sftp.renames[0][0], "/tmp/report.txt")
        self.assertTrue(sftp.renames[0][1].endswith(".bak"))
        self.assertEqual(
            sftp.renames[1],
            ("/tmp/.report.txt.anhu-123.tmp", "/tmp/report.txt"),
        )
        self.assertEqual(
            sftp.renames[2],
            (sftp.renames[0][1], "/tmp/report.txt"),
        )
        self.assertEqual(sftp.removed, [])


if __name__ == "__main__":
    unittest.main()

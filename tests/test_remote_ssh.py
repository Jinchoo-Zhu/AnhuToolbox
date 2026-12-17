# -*- coding: utf-8 -*-
"""AsyncSSH terminal runtime and strict host-key verification tests."""

import asyncio
import base64
import os
import threading
import time
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

import asyncssh
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from anhutoolbox.remote import (
    RemoteHostInput,
    RemoteHostStore,
    SSHSessionWorker,
)
from anhutoolbox.remote.ssh import (
    _disabled_agent_path,
    _known_host_target,
    open_strict_connection,
)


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
    def __init__(self, *, password="secret", user_key=None, banner=""):
        self.password = password
        self.user_key = user_key
        self.banner = banner
        self.connection = None

    def connection_made(self, connection):
        self.connection = connection

    def begin_auth(self, username):
        if self.banner and self.connection is not None:
            self.connection.send_auth_banner(self.banner)
        return True

    def password_auth_supported(self):
        return self.user_key is None

    def validate_password(self, username, password):
        return username == "tester" and password == self.password

    def public_key_auth_supported(self):
        return self.user_key is not None

    def validate_public_key(self, username, key):
        return (
            self.user_key is not None
            and username == "tester"
            and key.export_public_key() == self.user_key.export_public_key()
        )

    def session_requested(self):
        return self._handle_session

    @staticmethod
    async def _handle_session(reader, writer, error_writer):
        writer.write(b"ready\r\n")
        while True:
            data = await reader.read(4096)
            if not data:
                break
            writer.write(b"echo:" + data)


class _LocalSSHServer:
    def __init__(
        self, *, host_key, password="secret", user_key=None, banner="",
    ):
        self.host_key = host_key
        self.password = password
        self.user_key = user_key
        self.banner = banner
        self.port = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._error = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()
        if not self._ready.wait(10):
            raise RuntimeError("本地 SSH 测试服务器启动超时")
        if self._error is not None:
            raise self._error
        return self

    def close(self):
        self._stop.set()
        self._thread.join(timeout=10)
        if self._thread.is_alive():
            raise RuntimeError("本地 SSH 测试服务器未关闭")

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
        listener = await asyncssh.listen(
            "127.0.0.1",
            0,
            server_host_keys=[self.host_key],
            server_factory=lambda: _TestSSHServer(
                password=self.password,
                user_key=self.user_key,
                banner=self.banner,
            ),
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


class RemoteSSHRuntimeTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.temp = tempfile.TemporaryDirectory()
        self.store = RemoteHostStore(
            os.path.join(self.temp.name, "remote", "hosts.db"),
            secret_protector=_FakeProtector(),
        )
        self.servers = []
        self.workers = []

    def tearDown(self):
        for worker in self.workers:
            if worker.isRunning():
                worker.force_stop()
                worker.wait(5000)
        for server in self.servers:
            server.close()
        self.store.close()
        self.temp.cleanup()

    def _server(self, **kwargs):
        server = _LocalSSHServer(**kwargs).start()
        self.servers.append(server)
        return server

    def _worker(self, host_id, **kwargs):
        worker = SSHSessionWorker(
            self.store,
            host_id,
            connect_timeout=20,
            login_timeout=20,
            **kwargs,
        )
        self.workers.append(worker)
        return worker

    def _host(self, port, *, password="secret", private_key=None):
        return self.store.create_host(RemoteHostInput(
            name="本地测试",
            hostname="127.0.0.1",
            port=port,
            username="tester",
            group_name="测试",
            auth_type="private_key" if private_key else "password",
            password=None if private_key else password,
            private_key=private_key,
        ))

    def _trust_server_key(self, server):
        key = server.host_key
        return self.store.trust_host_key(
            "127.0.0.1",
            server.port,
            key.algorithm,
            key.export_public_key("openssh").decode("ascii").strip(),
            key.get_fingerprint("sha256"),
        )

    @staticmethod
    def _wait_for_signal(spy, timeout=30000):
        deadline = time.monotonic() + timeout / 1000.0
        while time.monotonic() < deadline:
            APP.processEvents()
            if spy.count():
                return True
            QTest.qWait(20)
        APP.processEvents()
        return bool(spy.count())

    @staticmethod
    def _wait_until(predicate, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            APP.processEvents()
            if predicate():
                return True
            QTest.qWait(20)
        APP.processEvents()
        return bool(predicate())

    def test_known_host_target_formats_default_and_custom_ports(self):
        self.assertEqual(_known_host_target("example.com", 22), "example.com")
        self.assertEqual(
            _known_host_target("example.com", 2222),
            "[example.com]:2222",
        )
        self.assertEqual(_known_host_target("::1", 22), "::1")
        self.assertEqual(_known_host_target("::1", 2222), "[::1]:2222")

    def test_unknown_host_key_is_reported_before_authentication(self):
        server = self._server(host_key=asyncssh.generate_private_key("ssh-ed25519"))
        host = self._host(server.port)
        worker = self._worker(host.id)
        required = QSignalSpy(worker.host_key_required)
        errors = QSignalSpy(worker.error_occurred)
        worker.start()
        self.assertTrue(self._wait_for_signal(required))
        self.assertEqual(errors.count(), 0)
        candidate = required.at(0)[0]
        self.assertEqual(candidate.hostname, "127.0.0.1")
        self.assertEqual(candidate.port, server.port)
        self.assertEqual(candidate.algorithm, "ssh-ed25519")
        self.assertEqual(
            candidate.fingerprint,
            server.host_key.get_fingerprint("sha256"),
        )
        self.assertIn(
            server.host_key.export_public_key("openssh").decode().strip(),
            candidate.public_key,
        )
        self.assertTrue(worker.wait(5000))

    def test_password_terminal_streams_output_and_accepts_input(self):
        server = self._server(host_key=asyncssh.generate_private_key("ssh-ed25519"))
        host = self._host(server.port)
        self._trust_server_key(server)
        worker = self._worker(host.id, columns=101, rows=31)
        connected = QSignalSpy(worker.connected)
        output = QSignalSpy(worker.output_received)
        errors = QSignalSpy(worker.error_occurred)
        worker.start()
        self.assertTrue(self._wait_for_signal(connected))
        self.assertEqual(errors.count(), 0)

        chunks = []
        output_index = 0

        def collect_output():
            nonlocal output_index
            while output_index < output.count():
                chunks.append(bytes(output.at(output_index)[0]))
                output_index += 1
            return b"ready" in b"".join(chunks)

        self.assertTrue(self._wait_until(collect_output))
        worker.write("hello\r")
        self.assertTrue(self._wait_until(
            lambda: collect_output()
            and b"echo:hello" in b"".join(chunks),
        ))

        metadata = connected.at(0)[0]
        self.assertEqual(metadata["columns"], 101)
        self.assertEqual(metadata["rows"], 31)
        self.assertEqual(metadata["hostname"], "127.0.0.1")
        worker.request_disconnect()
        self.assertTrue(worker.wait(5000))

    def test_authentication_banner_is_forwarded_to_the_terminal(self):
        server = self._server(
            host_key=asyncssh.generate_private_key("ssh-ed25519"),
            banner=(
                "Authorized users only.\r\n"
                "All activities may be monitored and reported."
            ),
        )
        host = self._host(server.port)
        self._trust_server_key(server)
        worker = self._worker(host.id)
        banners = QSignalSpy(worker.auth_banner_received)
        connected = QSignalSpy(worker.connected)
        worker.start()
        self.assertTrue(self._wait_for_signal(banners))
        self.assertTrue(self._wait_for_signal(connected))
        self.assertIn("Authorized users only.", banners.at(0)[0])
        self.assertIn("All activities may be monitored", banners.at(0)[0])
        worker.request_disconnect()
        self.assertTrue(worker.wait(5000))

    def test_inline_private_key_authentication(self):
        server_key = asyncssh.generate_private_key("ssh-ed25519")
        user_key = asyncssh.generate_private_key("ssh-ed25519")
        server = self._server(host_key=server_key, user_key=user_key)
        private_key = user_key.export_private_key("openssh").decode("utf-8")
        host = self._host(server.port, private_key=private_key)
        self._trust_server_key(server)
        worker = self._worker(host.id)
        connected = QSignalSpy(worker.connected)
        errors = QSignalSpy(worker.error_occurred)
        worker.start()
        self.assertTrue(self._wait_for_signal(connected))
        self.assertEqual(errors.count(), 0)
        worker.request_disconnect()
        self.assertTrue(worker.wait(5000))

    def test_wrong_password_returns_clear_authentication_error(self):
        server = self._server(host_key=asyncssh.generate_private_key("ssh-ed25519"))
        host = self._host(server.port, password="wrong")
        self._trust_server_key(server)
        worker = self._worker(host.id)
        errors = QSignalSpy(worker.error_occurred)
        worker.start()
        self.assertTrue(self._wait_for_signal(errors))
        self.assertIn("认证失败", errors.at(0)[0])
        self.assertTrue(worker.wait(5000))

    def test_changed_host_key_is_rejected_with_both_fingerprints(self):
        first_server = self._server(
            host_key=asyncssh.generate_private_key("ssh-ed25519"))
        old_key = first_server.host_key
        first_server.close()
        self.servers.remove(first_server)

        second_server = self._server(
            host_key=asyncssh.generate_private_key("ssh-ed25519"))
        host = self._host(second_server.port)
        self.store.trust_host_key(
            "127.0.0.1",
            second_server.port,
            old_key.algorithm,
            old_key.export_public_key("openssh").decode("ascii"),
            old_key.get_fingerprint("sha256"),
        )
        worker = self._worker(host.id)
        errors = QSignalSpy(worker.error_occurred)
        worker.start()
        self.assertTrue(self._wait_for_signal(errors))
        message = errors.at(0)[0]
        self.assertIn("主机密钥已变化", message)
        self.assertIn(old_key.get_fingerprint("sha256"), message)
        self.assertIn(
            second_server.host_key.get_fingerprint("sha256"), message)
        self.assertTrue(worker.wait(5000))

    def test_pinned_key_cannot_be_bypassed_by_changing_algorithm(self):
        server = self._server(
            host_key=asyncssh.generate_private_key(
                "ssh-rsa", key_size=2048))
        host = self._host(server.port)
        previous = asyncssh.generate_private_key("ssh-ed25519")
        self.store.trust_host_key(
            "127.0.0.1",
            server.port,
            previous.algorithm,
            previous.export_public_key("openssh").decode("ascii"),
            previous.get_fingerprint("sha256"),
        )
        worker = self._worker(host.id)
        errors = QSignalSpy(worker.error_occurred)
        required = QSignalSpy(worker.host_key_required)
        worker.start()
        self.assertTrue(self._wait_for_signal(errors))
        self.assertEqual(required.count(), 0)
        message = errors.at(0)[0]
        self.assertIn("主机密钥已变化", message)
        self.assertIn(previous.get_fingerprint("sha256"), message)
        self.assertIn(server.host_key.get_fingerprint("sha256"), message)
        self.assertTrue(worker.wait(5000))

    def test_force_stop_before_thread_start_never_connects(self):
        worker = self._worker(self._host(22).id)
        worker.force_stop()
        connector = AsyncMock()
        with patch(
            "anhutoolbox.remote.ssh.open_strict_connection",
            connector,
        ):
            worker.start()
            self.assertTrue(worker.wait(5000))
        connector.assert_not_awaited()


class SSHConnectionOptionTests(unittest.TestCase):
    class _Store:
        def __init__(self, credentials):
            self._credentials = credentials

        def credentials(self, _host_id):
            return self._credentials

        def list_host_keys(self, _hostname, _port):
            return []

    def _connect_kwargs(self, credentials):
        store = self._Store(credentials)
        host = SimpleNamespace(
            id="host-1", hostname="127.0.0.1", port=22, username="tester")

        async def run():
            stop_event = asyncio.Event()
            return await open_strict_connection(store, host, stop_event)

        connector = AsyncMock(return_value=object())
        with patch(
            "anhutoolbox.remote.ssh.asyncssh.connect", new=connector,
        ):
            asyncio.run(run())
        connector.assert_awaited_once()
        return connector.await_args.kwargs

    def test_agent_auth_leaves_asyncssh_agent_enabled(self):
        kwargs = self._connect_kwargs(SimpleNamespace(
            auth_type="agent", password=None, private_key="",
            private_key_path="", passphrase="",
        ))
        self.assertNotIn("client_keys", kwargs)
        self.assertNotIn("agent_path", kwargs)
        self.assertEqual(kwargs["preferred_auth"], ("publickey",))
        self.assertTrue(isinstance(
            kwargs["known_hosts"], asyncssh.SSHKnownHosts))
        self.assertTrue(bool(kwargs["known_hosts"]))

    def test_private_key_auth_disables_other_agent_keys(self):
        key = asyncssh.generate_private_key("ssh-ed25519")
        kwargs = self._connect_kwargs(SimpleNamespace(
            auth_type="private_key", password=None,
            private_key=key.export_private_key("openssh").decode("utf-8"),
            private_key_path="", passphrase="",
        ))
        self.assertEqual(len(kwargs["client_keys"]), 1)
        self.assertEqual(kwargs["agent_path"], _disabled_agent_path())
        self.assertFalse(os.path.exists(kwargs["agent_path"]))

    def test_password_auth_does_not_create_agent_credentials(self):
        kwargs = self._connect_kwargs(SimpleNamespace(
            auth_type="password", password="secret",
            private_key="", private_key_path="", passphrase="",
        ))
        self.assertEqual(kwargs["password"], "secret")
        self.assertIsNone(kwargs["client_keys"])
        self.assertEqual(kwargs["agent_identities"], [])


if __name__ == "__main__":
    unittest.main()

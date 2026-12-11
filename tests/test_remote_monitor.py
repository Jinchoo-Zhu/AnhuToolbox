# -*- coding: utf-8 -*-
"""Linux metric parsing and strict SSH sampling tests."""

import asyncio
import base64
import os
import tempfile
import threading
import time
import unittest

import asyncssh
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from anhutoolbox.remote.monitor import (
    LinuxMetricSampler,
    LinuxMonitorWorker,
    RemoteMonitorError,
    parse_df_output,
    parse_loadavg,
    parse_meminfo,
    parse_net_dev,
    parse_proc_stat,
    parse_uptime,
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

    @staticmethod
    async def _handle_session(reader, writer, error_writer):
        writer.write(
            b"Filesystem 1024-blocks Used Available Capacity Mounted on\n"
            b"/dev/fake 1048576 262144 786432 25% /\n"
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()


class _LocalMonitorServer:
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
            raise RuntimeError("本地监控测试服务器启动超时")
        if self._error is not None:
            raise self._error
        return self

    def close(self):
        self._stop.set()
        self._thread.join(timeout=10)
        if self._thread.is_alive():
            raise RuntimeError("本地监控测试服务器未关闭")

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
            session_factory=_TestSSHServer._handle_session,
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


_PROC_STAT_1 = """cpu  100 0 50 850 0 0 0 0 0 0
cpu0 100 0 50 850 0 0 0 0 0 0
"""

_PROC_STAT_2 = """cpu  140 0 60 900 0 0 0 0 0 0
cpu0 140 0 60 900 0 0 0 0 0 0
"""

_MEMINFO = """MemTotal:       2048000 kB
MemFree:         512000 kB
MemAvailable:   1024000 kB
SwapTotal:       409600 kB
SwapFree:        307200 kB
"""

_LOADAVG = "0.50 0.75 1.00 2/123 456\n"
_UPTIME = "12345.67 45678.90\n"

_NET_DEV_1 = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 1000 1 0 0 0 0 0 0 1000 1 0 0 0 0 0 0
  eth0: 100000 100 0 0 0 0 0 0 50000 50 0 0 0 0 0 0
"""

_NET_DEV_2 = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 2000 2 0 0 0 0 0 0 2000 2 0 0 0 0 0 0
  eth0: 104000 104 0 0 0 0 0 0 52000 52 0 0 0 0 0 0
"""

_DF = """Filesystem 1024-blocks Used Available Capacity Mounted on
/dev/sda1 1048576 262144 786432 25% /
"""


class LinuxMetricParserTests(unittest.TestCase):
    def test_fixed_linux_sources_are_parsed_and_validated(self):
        cpu = parse_proc_stat(_PROC_STAT_1)
        self.assertEqual(cpu.total, 1000)
        self.assertEqual(cpu.idle, 850)
        memory = parse_meminfo(_MEMINFO)
        self.assertEqual(memory["memory_total"], 2048000 * 1024)
        self.assertEqual(memory["memory_used"], 1024000 * 1024)
        self.assertEqual(memory["swap_used"], 102400 * 1024)
        load = parse_loadavg(_LOADAVG)
        self.assertEqual(load["running_tasks"], 2)
        self.assertEqual(load["total_tasks"], 123)
        self.assertEqual(parse_uptime(_UPTIME), 12345.67)
        network = parse_net_dev(_NET_DEV_1)
        self.assertEqual(set(network), {"eth0"})
        self.assertEqual(network["eth0"].received_bytes, 100000)
        disks = parse_df_output(_DF)
        self.assertEqual(len(disks), 1)
        self.assertEqual(disks[0].total_bytes, 1024 ** 3)
        self.assertEqual(disks[0].percent, 25.0)

        with self.assertRaises(RemoteMonitorError):
            parse_proc_stat("cpu invalid\n")
        with self.assertRaises(RemoteMonitorError):
            parse_meminfo("MemFree: 1 kB\n")
        with self.assertRaises(RemoteMonitorError):
            parse_loadavg("1 2 3 4/3 5\n")
        with self.assertRaises(RemoteMonitorError):
            parse_uptime("-1 0\n")
        with self.assertRaises(RemoteMonitorError):
            parse_net_dev(
                "eth0: bad 2 0 0 0 0 0 0 10 0 0 0 0 0 0 0\n")
        with self.assertRaises(RemoteMonitorError):
            parse_df_output(
                "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
                "/dev/x bad 1 1 1% /\n")

    def test_sampler_calculates_cpu_and_network_deltas(self):
        sampler = LinuxMetricSampler()
        first = sampler.build(
            hostname="demo\n",
            proc_stat=_PROC_STAT_1,
            meminfo=_MEMINFO,
            loadavg=_LOADAVG,
            uptime=_UPTIME,
            net_dev=_NET_DEV_1,
            df_output=_DF,
            captured_at=10.0,
        )
        self.assertIsNone(first.cpu_percent)
        self.assertEqual(first.networks[0]["download_bytes_per_second"], 0)
        second = sampler.build(
            hostname="demo\n",
            proc_stat=_PROC_STAT_2,
            meminfo=_MEMINFO,
            loadavg=_LOADAVG,
            uptime=_UPTIME,
            net_dev=_NET_DEV_2,
            df_output=_DF,
            captured_at=12.0,
        )
        self.assertEqual(second.cpu_percent, 50.0)
        self.assertEqual(second.networks[0]["interface"], "eth0")
        self.assertEqual(second.networks[0]["download_bytes_per_second"], 2000)
        self.assertEqual(second.networks[0]["upload_bytes_per_second"], 1000)
        self.assertAlmostEqual(second.memory_percent, 50.0)


class LinuxMonitorWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.temp.name, "remote-root")
        proc = os.path.join(self.root, "proc")
        os.makedirs(os.path.join(proc, "sys", "kernel"))
        os.makedirs(os.path.join(proc, "net"))
        fixtures = {
            "stat": _PROC_STAT_1,
            "meminfo": _MEMINFO,
            "loadavg": _LOADAVG,
            "uptime": _UPTIME,
            "net/dev": _NET_DEV_1,
            "sys/kernel/hostname": "demo-host\n",
        }
        for relative, content in fixtures.items():
            path = os.path.join(proc, *relative.split("/"))
            with open(path, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(content)
        self.server = _LocalMonitorServer(self.root).start()
        self.store = RemoteHostStore(
            os.path.join(self.temp.name, "remote", "hosts.db"),
            secret_protector=_FakeProtector(),
        )
        host = self.store.create_host(RemoteHostInput(
            name="Linux 监控",
            hostname="127.0.0.1",
            port=self.server.port,
            username="tester",
            password="secret",
        ))
        key = self.server.host_key
        self.store.trust_host_key(
            "127.0.0.1",
            self.server.port,
            key.algorithm,
            key.export_public_key("openssh").decode("ascii"),
            key.get_fingerprint("sha256"),
        )
        self.worker = LinuxMonitorWorker(
            self.store,
            host.id,
            interval=1.0,
            connect_timeout=20,
            login_timeout=20,
        )

    def tearDown(self):
        if self.worker.isRunning():
            self.worker.force_stop()
            self.worker.wait(5000)
        self.store.close()
        self.server.close()
        self.temp.cleanup()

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

    def test_worker_samples_fixed_linux_sources_over_strict_connection(self):
        connected = QSignalSpy(self.worker.connected)
        snapshots = QSignalSpy(self.worker.snapshot)
        errors = QSignalSpy(self.worker.error_occurred)
        sample_errors = QSignalSpy(self.worker.sample_error)
        self.worker.start()
        self.assertTrue(self._wait_for(connected))
        self.assertTrue(
            self._wait_for(snapshots),
            "errors={} sample_errors={}".format(
                [errors.at(index) for index in range(errors.count())],
                [sample_errors.at(index)
                 for index in range(sample_errors.count())],
            ),
        )
        snapshot = snapshots.at(0)[0]
        self.assertEqual(snapshot.hostname, "demo-host")
        self.assertEqual(snapshot.memory_total, 2048000 * 1024)
        self.assertEqual(snapshot.disks[0].mount_point, "/")
        self.assertEqual(errors.count(), 0)
        self.assertEqual(sample_errors.count(), 0)
        self.worker.force_stop()
        self.assertTrue(self.worker.wait(5000))


if __name__ == "__main__":
    unittest.main()

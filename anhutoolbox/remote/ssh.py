# -*- coding: utf-8 -*-
"""Strict AsyncSSH sessions running in a dedicated Qt thread."""

import asyncio
from dataclasses import asdict, dataclass
import os
import tempfile
import threading

import asyncssh
from PySide6.QtCore import QThread, Signal

from .store import HostKeyChangedError, RemoteStoreError


class RemoteSSHError(RuntimeError):
    """SSH 会话失败。"""


@dataclass(frozen=True)
class HostKeyCandidate:
    hostname: str
    port: int
    algorithm: str
    public_key: str
    fingerprint: str

    def as_dict(self):
        return asdict(self)


class UnknownHostKey(RemoteSSHError):
    """首次连接，需要用户确认服务器主机密钥。"""

    def __init__(self, candidate):
        super().__init__("首次连接需要确认服务器主机密钥。")
        self.candidate = candidate


async def _await_or_stop(awaitable, stop_event):
    """Await one connection step while remaining promptly cancellable."""
    operation = asyncio.ensure_future(awaitable)
    stop_wait = asyncio.create_task(stop_event.wait())
    done, pending = await asyncio.wait(
        {operation, stop_wait},
        return_when=asyncio.FIRST_COMPLETED,
    )
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    if stop_wait in done:
        operation.cancel()
        await asyncio.gather(operation, return_exceptions=True)
        return None
    return operation.result()


class _StrictHostKeyClient(asyncssh.SSHClient):
    def __init__(self, auth_banner_callback=None):
        self.captured_key = None
        self._auth_banner_callback = auth_banner_callback

    def validate_host_public_key(self, host, addr, port, key):
        self.captured_key = key
        return False

    def auth_banner_received(self, msg, lang):
        if self._auth_banner_callback is not None:
            self._auth_banner_callback(str(msg), str(lang))


def _candidate_from_key(hostname, port, key):
    try:
        public_key = key.export_public_key("openssh").decode("ascii")
        fingerprint = key.get_fingerprint("sha256")
    except Exception as exc:
        raise RemoteSSHError("无法读取服务器主机密钥。") from exc
    algorithm = key.algorithm
    if isinstance(algorithm, bytes):
        algorithm = algorithm.decode("ascii", "replace")
    else:
        algorithm = str(algorithm)
    return HostKeyCandidate(
        hostname=str(hostname),
        port=int(port),
        algorithm=algorithm,
        public_key=public_key,
        fingerprint=str(fingerprint),
    )


def _known_host_target(hostname, port):
    host = str(hostname)
    if int(port) == 22:
        # AsyncSSH 在默认端口时按不带端口形式匹配 known_hosts（IPv6 也不加
        # 方括号），加了方括号会永远匹配不上。
        return host
    # OpenSSH known_hosts requires brackets whenever a port is present,
    # including ordinary host names: [example.com]:2222.
    return "[{}]:{}".format(host, int(port))


def _disabled_agent_path():
    """返回一个不存在的 agent 路径，用于在私钥认证模式彻底禁用 SSH Agent。

    AsyncSSH 2.24 没有“禁用 agent”的可选项：agent_path=None 会被归一成
    空串，在 Windows 上仍会回退到系统默认 OpenSSH Agent。指向不存在的路径
    后其内部连接失败会被当成“没有 agent 密钥”，不会混入 Agent 里的其它密钥。
    """
    return os.path.join(tempfile.gettempdir(), "anhutoolbox-no-ssh-agent")


def known_host_lines(trusted_keys, hostname, port):
    target = _known_host_target(hostname, port)
    return [
        "{} {}".format(target, key.public_key)
        for key in trusted_keys
    ]


async def open_strict_connection(
    store,
    host,
    stop_event,
    *,
    connect_timeout=15.0,
    login_timeout=30.0,
    on_auth_banner=None,
):
    """Open a connection using only pinned in-memory host keys."""
    credentials = store.credentials(host.id)
    trusted_keys = store.list_host_keys(host.hostname, host.port)
    client = _StrictHostKeyClient(on_auth_banner)
    known_hosts_data = "\n".join(known_host_lines(
        trusted_keys, host.hostname, host.port))
    kwargs = {
        "host": host.hostname,
        "port": host.port,
        "username": host.username,
        # 传 SSHKnownHosts 对象（即使为空也是真值），避免 AsyncSSH 在
        # known_hosts 为空 bytes/list 时回退读取 ~/.ssh/known_hosts。
        "known_hosts": asyncssh.SSHKnownHosts(known_hosts_data),
        # Manual validation below must still see a different algorithm so a
        # changed host key cannot masquerade as a first-seen key.
        "server_host_key_algs": "default",
        "config": [],
        "client_factory": lambda: client,
        "connect_timeout": max(1.0, float(connect_timeout)),
        "login_timeout": max(1.0, float(login_timeout)),
        "keepalive_interval": 20,
        "keepalive_count_max": 3,
        "encoding": None,
    }
    if credentials.auth_type == "password":
        kwargs.update({
            "password": credentials.password,
            "client_keys": None,
            "agent_identities": [],
            "preferred_auth": ("password", "keyboard-interactive"),
        })
    elif credentials.auth_type == "private_key":
        if credentials.private_key:
            try:
                key = asyncssh.import_private_key(
                    credentials.private_key,
                    passphrase=credentials.passphrase or None,
                )
            except Exception as exc:
                raise RemoteSSHError(
                    "私钥无法读取，请检查格式或口令。") from exc
            client_keys = [key]
        else:
            path = os.path.expanduser(credentials.private_key_path)
            if not path or not os.path.isfile(path):
                raise RemoteSSHError("私钥文件不存在或无法读取。")
            client_keys = [path]
        kwargs.update({
            "client_keys": client_keys,
            "passphrase": credentials.passphrase or None,
            "agent_path": _disabled_agent_path(),
            "preferred_auth": ("publickey",),
        })
    else:
        kwargs.update({
            # 不传 client_keys 时 AsyncSSH 才会启用 SSH Agent；传 None 会
            # 关闭公钥认证并禁用 Agent，导致 Agent 认证必然失败。
            "preferred_auth": ("publickey",),
        })

    async def connect_async():
        # AsyncSSH 2.24 returns an async context-manager wrapper rather
        # than a coroutine, which asyncio.create_task() cannot schedule.
        return await asyncssh.connect(**kwargs)

    connect_task = asyncio.create_task(connect_async())
    stop_task = asyncio.create_task(stop_event.wait())
    done, pending = await asyncio.wait(
        {connect_task, stop_task},
        return_when=asyncio.FIRST_COMPLETED,
    )
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    if stop_task in done:
        connect_task.cancel()
        try:
            await connect_task
        except (asyncio.CancelledError, Exception):
            pass
        raise RemoteSSHError("连接已取消。")
    try:
        return await connect_task
    except asyncssh.HostKeyNotVerifiable as exc:
        if client.captured_key is None:
            raise RemoteSSHError("无法验证服务器主机密钥。") from exc
        candidate = _candidate_from_key(
            host.hostname, host.port, client.captured_key)
        stored = store.get_host_key(
            host.hostname, host.port, candidate.algorithm)
        if stored is not None:
            raise HostKeyChangedError(
                host.hostname,
                host.port,
                candidate.algorithm,
                stored.fingerprint,
                candidate.fingerprint,
            ) from exc
        if trusted_keys:
            expected = trusted_keys[0]
            raise HostKeyChangedError(
                host.hostname,
                host.port,
                candidate.algorithm,
                expected.fingerprint,
                candidate.fingerprint,
            ) from exc
        raise UnknownHostKey(candidate) from exc


class SSHSessionWorker(QThread):
    """Owns one SSH connection and exposes a thread-safe terminal API."""

    connected = Signal(object)
    auth_banner_received = Signal(str)
    output_received = Signal(bytes)
    stderr_received = Signal(bytes)
    host_key_required = Signal(object)
    state_changed = Signal(str)
    error_occurred = Signal(str)
    disconnected = Signal(object)

    def __init__(
        self,
        store,
        host_id,
        *,
        columns=120,
        rows=36,
        term_type="xterm-256color",
        connect_timeout=15.0,
        login_timeout=30.0,
        parent=None,
    ):
        super().__init__(parent)
        self._store = store
        self._host_id = str(host_id)
        self._columns = max(20, int(columns))
        self._rows = max(5, int(rows))
        self._term_type = str(term_type or "xterm-256color")
        self._connect_timeout = max(1.0, float(connect_timeout))
        self._login_timeout = max(1.0, float(login_timeout))
        self._loop = None
        self._loop_ready = threading.Event()
        self._pending_lock = threading.Lock()
        self._pending = []
        self._connection = None
        self._process = None
        self._stop_event = None
        self._stop_requested = threading.Event()
        self._disconnect_reason = ""

    def run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._loop_ready.set()
        try:
            loop.run_until_complete(self._run_session())
        except Exception as exc:
            self.state_changed.emit("连接失败")
            self.error_occurred.emit(self._friendly_error(exc))
        finally:
            self._loop_ready.clear()
            self._loop = None
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                asyncio.set_event_loop(None)
                loop.close()

    def write(self, data):
        payload = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        self._submit("write", payload)

    def resize(self, columns, rows):
        self._submit(
            "resize",
            max(20, int(columns)),
            max(5, int(rows)),
        )

    def request_disconnect(self, reason="用户断开连接"):
        self._disconnect_reason = str(reason or "用户断开连接")
        self._submit("disconnect")

    def force_stop(self):
        self._disconnect_reason = "会话已停止"
        self._stop_requested.set()
        self.requestInterruption()
        if self._loop is not None and self._stop_event is not None:
            try:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            except RuntimeError:
                pass
        self._submit("disconnect")

    def _submit(self, action, *args):
        item = (action, args)
        loop = self._loop
        if loop is None or not self._loop_ready.is_set():
            with self._pending_lock:
                self._pending.append(item)
            return
        try:
            loop.call_soon_threadsafe(self._apply_command, action, args)
        except RuntimeError:
            with self._pending_lock:
                self._pending.append(item)

    def _apply_command(self, action, args):
        if action == "write":
            process = self._process
            if process is not None and process.stdin is not None:
                try:
                    process.stdin.write(args[0])
                except (BrokenPipeError, ConnectionError):
                    pass
            return
        if action == "resize":
            process = self._process
            if process is not None:
                process.change_terminal_size(args[0], args[1])
            return
        if action == "disconnect":
            if self._process is not None:
                self._process.close()
            if self._connection is not None:
                self._connection.close()
            if self._stop_event is not None:
                self._stop_event.set()

    def _drain_pending(self):
        with self._pending_lock:
            pending = self._pending
            self._pending = []
        for action, args in pending:
            self._apply_command(action, args)

    async def _run_session(self):
        self._stop_event = asyncio.Event()
        if self._stop_requested.is_set():
            self._stop_event.set()
            return
        self.state_changed.emit("正在验证主机密钥")
        connection = None
        process = None
        try:
            host = self._store.get_host(self._host_id)
            trusted_keys = self._store.list_host_keys(
                host.hostname, host.port)
            connection = await self._connect(host, trusted_keys)
            self._connection = connection
            if self._stop_event.is_set():
                return
            self.state_changed.emit("正在打开终端")
            process = await _await_or_stop(
                connection.create_process(
                    term_type=self._term_type,
                    term_size=(self._columns, self._rows),
                    encoding=None,
                ),
                self._stop_event,
            )
            if process is None:
                return
            self._process = process
            self._drain_pending()
            self.state_changed.emit("已连接")
            self.connected.emit({
                "host_id": host.id,
                "hostname": host.hostname,
                "port": host.port,
                "username": host.username,
                "server_version": str(connection.get_extra_info(
                    "server_version", "")),
                "term_type": self._term_type,
                "columns": self._columns,
                "rows": self._rows,
            })
            await self._pump_process(process)
            exit_status = process.exit_status
            exit_signal = process.exit_signal
            if exit_signal is not None:
                exit_text = str(exit_signal)
            elif exit_status is None:
                exit_text = "已断开"
            else:
                exit_text = "退出码 {}".format(exit_status)
            self.disconnected.emit({
                "host_id": host.id,
                "exit_status": exit_status,
                "exit_signal": None if exit_signal is None else str(exit_signal),
                "reason": self._disconnect_reason or "远程会话已结束",
                "summary": exit_text,
            })
        except asyncio.CancelledError:
            raise
        except UnknownHostKey as exc:
            self.state_changed.emit("等待确认主机密钥")
            self.host_key_required.emit(exc.candidate)
        except HostKeyChangedError as exc:
            self.state_changed.emit("主机密钥已变化")
            self.error_occurred.emit(
                "服务器主机密钥已变化，已拒绝连接。\n"
                "旧指纹：{}\n新指纹：{}\n"
                "只有确认服务器确实更换密钥后，才应在主机详情中手动重新信任。"
                .format(exc.expected, exc.actual)
            )
        except Exception as exc:
            if self._stop_requested.is_set():
                return
            self.state_changed.emit("连接失败")
            self.error_occurred.emit(self._friendly_error(exc))
        finally:
            await self._close_transport(process, connection)
            self._process = None
            self._connection = None

    async def _connect(self, host, trusted_keys):
        return await open_strict_connection(
            self._store,
            host,
            self._stop_event,
            connect_timeout=self._connect_timeout,
            login_timeout=self._login_timeout,
            on_auth_banner=lambda message, _lang:
            self.auth_banner_received.emit(message),
        )

    async def _pump_process(self, process):
        async def copy_stream(stream, signal):
            if stream is None:
                return
            while True:
                data = await stream.read(65536)
                if not data:
                    return
                signal.emit(bytes(data))

        stdout_task = asyncio.create_task(
            copy_stream(process.stdout, self.output_received))
        stderr_task = asyncio.create_task(
            copy_stream(process.stderr, self.stderr_received))
        exit_task = asyncio.create_task(process.wait())
        stop_task = asyncio.create_task(self._stop_event.wait())
        tasks = {stdout_task, stderr_task, exit_task, stop_task}
        done, pending = await asyncio.wait(
            tasks, return_when=asyncio.FIRST_COMPLETED)
        if stop_task in done:
            process.close()
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if exit_task in done and not exit_task.cancelled():
            try:
                exit_task.result()
            except Exception:
                pass

    async def _close_transport(self, process, connection):
        if process is not None:
            try:
                process.close()
                await process.wait_closed()
            except Exception:
                pass
        if connection is not None:
            try:
                connection.close()
                await connection.wait_closed()
            except Exception:
                pass

    @staticmethod
    def _friendly_error(error):
        if isinstance(error, (RemoteSSHError, RemoteStoreError,
                              HostKeyChangedError)):
            return str(error)
        if isinstance(error, asyncssh.PermissionDenied):
            return "SSH 认证失败，请检查用户名、密码、私钥或 SSH Agent。"
        if isinstance(error, (asyncssh.ConnectionLost, ConnectionResetError,
                              ConnectionAbortedError, BrokenPipeError)):
            return "SSH 连接已中断。"
        if isinstance(error, (asyncio.TimeoutError, TimeoutError)):
            return "连接 SSH 服务器超时。"
        if isinstance(error, OSError):
            return "无法连接 SSH 服务器：{}".format(error)
        text = str(error).strip()
        return text or "SSH 会话失败。"

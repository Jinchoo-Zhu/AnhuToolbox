# -*- coding: utf-8 -*-
"""Strict, cancelable SFTP operations running in a dedicated Qt thread."""

import asyncio
from dataclasses import asdict, dataclass
import os
import posixpath
import secrets
import stat as stat_module
import threading

import asyncssh
from PySide6.QtCore import QThread, Signal

from .ssh import (
    HostKeyChangedError,
    RemoteSSHError,
    UnknownHostKey,
    _await_or_stop,
    open_strict_connection,
)
from .store import RemoteStoreError


_MAX_IN_MEMORY_FILE = 8 * 1024 * 1024
_TRANSFER_CHUNK = 256 * 1024


class RemoteSFTPError(RemoteSSHError):
    """SFTP request failed."""


@dataclass(frozen=True)
class RemoteFileEntry:
    name: str
    path: str
    size: int
    mode: int
    mtime: int
    is_dir: bool
    is_symlink: bool
    uid: int = -1
    gid: int = -1
    user: str = ""
    group: str = ""

    @property
    def permissions(self):
        return stat_module.filemode(self.mode)

    @property
    def owner(self):
        user = self.user or (str(self.uid) if self.uid >= 0 else "")
        group = self.group or (str(self.gid) if self.gid >= 0 else "")
        if user and group:
            return "{}:{}".format(user, group)
        return user or group or "-"

    def as_dict(self):
        return asdict(self)


def _parse_owner_maps(passwd_text, group_text):
    users = {}
    groups = {}
    for line in str(passwd_text or "").splitlines():
        fields = line.split(":")
        if len(fields) < 4:
            continue
        try:
            users[int(fields[2])] = fields[0]
        except ValueError:
            continue
    for line in str(group_text or "").splitlines():
        fields = line.split(":")
        if len(fields) < 3:
            continue
        try:
            groups[int(fields[2])] = fields[0]
        except ValueError:
            continue
    return users, groups


def _owner_names(attrs, owner_maps):
    users, groups = owner_maps
    try:
        uid = int(attrs.uid)
    except (AttributeError, TypeError, ValueError):
        uid = -1
    try:
        gid = int(attrs.gid)
    except (AttributeError, TypeError, ValueError):
        gid = -1
    return (
        uid,
        gid,
        users.get(uid, ""),
        groups.get(gid, ""),
    )


def _entry_from_name(directory, item, owner_maps=({}, {})):
    name = str(item.filename)
    if name in ("", ".", ".."):
        raise RemoteSFTPError("服务器返回了无效文件名。")
    mode = int(item.attrs.permissions or 0)
    uid, gid, user, group = _owner_names(item.attrs, owner_maps)
    return RemoteFileEntry(
        name=name,
        path=posixpath.join(str(directory), name),
        size=int(item.attrs.size or 0),
        mode=mode,
        mtime=int(item.attrs.mtime or 0),
        is_dir=stat_module.S_ISDIR(mode),
        is_symlink=stat_module.S_ISLNK(mode),
        uid=uid,
        gid=gid,
        user=user,
        group=group,
    )


def _entry_from_stat(path, attrs, owner_maps=({}, {})):
    mode = int(attrs.permissions or 0)
    uid, gid, user, group = _owner_names(attrs, owner_maps)
    return RemoteFileEntry(
        name=posixpath.basename(str(path).rstrip("/")) or "/",
        path=str(path),
        size=int(attrs.size or 0),
        mode=mode,
        mtime=int(attrs.mtime or 0),
        is_dir=stat_module.S_ISDIR(mode),
        is_symlink=stat_module.S_ISLNK(mode),
        uid=uid,
        gid=gid,
        user=user,
        group=group,
    )


class SFTPWorker(QThread):
    """Owns one pinned SSH/SFTP connection and a serial operation queue."""

    connected = Signal(object)
    request_finished = Signal(str, object)
    request_failed = Signal(str, str)
    progress = Signal(str, int, int)
    host_key_required = Signal(object)
    state_changed = Signal(str)
    error_occurred = Signal(str)
    disconnected = Signal(object)

    def __init__(
        self,
        store,
        host_id,
        *,
        connect_timeout=15.0,
        login_timeout=30.0,
        parent=None,
    ):
        super().__init__(parent)
        self._store = store
        self._host_id = str(host_id)
        self._connect_timeout = max(1.0, float(connect_timeout))
        self._login_timeout = max(1.0, float(login_timeout))
        self._loop = None
        self._loop_ready = threading.Event()
        self._pending_lock = threading.Lock()
        self._pending = []
        self._connection = None
        self._sftp = None
        self._stop_event = None
        self._stop_requested = threading.Event()
        self._host = None
        self._owner_maps = ({}, {})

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

    def listdir(self, path="."):
        return self._submit("listdir", path=path)

    def stat(self, path):
        return self._submit("stat", path=path)

    def stat_optional(self, path):
        return self._submit("stat_optional", path=path)

    def mkdir(self, path, mode=0o755):
        return self._submit("mkdir", path=path, mode=int(mode))

    def rename(self, old_path, new_path):
        return self._submit("rename", old_path=old_path, new_path=new_path)

    def remove(self, path, *, is_dir=False):
        return self._submit("remove", path=path, is_dir=bool(is_dir))

    def chmod(self, path, mode):
        return self._submit("chmod", path=path, mode=int(mode))

    def read_bytes(self, path, *, max_bytes=_MAX_IN_MEMORY_FILE):
        return self._submit(
            "read_bytes",
            path=path,
            max_bytes=max(1, int(max_bytes)),
        )

    def read_text(self, path, *, max_bytes=_MAX_IN_MEMORY_FILE):
        return self._submit(
            "read_text",
            path=path,
            max_bytes=max(1, int(max_bytes)),
        )

    def write_bytes(self, path, data):
        return self._submit("write_bytes", path=path, data=bytes(data))

    def write_text(self, path, text):
        return self._submit(
            "write_bytes",
            path=path,
            data=str(text).encode("utf-8"),
        )

    def upload(self, local_path, remote_path):
        return self._submit(
            "upload",
            local_path=os.path.abspath(os.fspath(local_path)),
            remote_path=str(remote_path),
        )

    def download(self, remote_path, local_path):
        return self._submit(
            "download",
            remote_path=str(remote_path),
            local_path=os.path.abspath(os.fspath(local_path)),
        )

    def request_disconnect(self):
        self._stop_requested.set()
        self.requestInterruption()
        if self._loop is not None and self._stop_event is not None:
            try:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            except RuntimeError:
                pass

    def force_stop(self):
        self.request_disconnect()

    def _submit(self, action, **kwargs):
        request_id = secrets.token_hex(12)
        item = (request_id, action, kwargs)
        loop = self._loop
        if loop is None or not self._loop_ready.is_set():
            with self._pending_lock:
                self._pending.append(item)
            return request_id
        try:
            loop.call_soon_threadsafe(self._enqueue, item)
        except RuntimeError:
            with self._pending_lock:
                self._pending.append(item)
        return request_id

    def _enqueue(self, item):
        queue = getattr(self, "_queue", None)
        if queue is not None:
            queue.put_nowait(item)

    def _drain_pending(self):
        with self._pending_lock:
            pending = self._pending
            self._pending = []
        for item in pending:
            self._queue.put_nowait(item)

    async def _run_session(self):
        self._stop_event = asyncio.Event()
        if self._stop_requested.is_set():
            self._stop_event.set()
            return
        self._queue = asyncio.Queue()
        connection = None
        sftp = None
        try:
            self.state_changed.emit("正在验证主机密钥")
            self._host = self._store.get_host(self._host_id)
            connection = await open_strict_connection(
                self._store,
                self._host,
                self._stop_event,
                connect_timeout=self._connect_timeout,
                login_timeout=self._login_timeout,
            )
            self._connection = connection
            if self._stop_event.is_set():
                return
            self.state_changed.emit("正在打开 SFTP")
            sftp = await _await_or_stop(
                connection.start_sftp_client(),
                self._stop_event,
            )
            if sftp is None:
                return
            self._sftp = sftp
            await self._load_owner_maps()
            try:
                raw_home_path = await _await_or_stop(
                    sftp.realpath("."),
                    self._stop_event,
                )
                if raw_home_path is None:
                    return
                home_path = posixpath.normpath(str(raw_home_path) or ".")
            except (asyncssh.SFTPError, OSError, ValueError):
                home_path = "."
            self._drain_pending()
            self.state_changed.emit("已连接")
            self.connected.emit({
                "host_id": self._host.id,
                "hostname": self._host.hostname,
                "port": self._host.port,
                "username": self._host.username,
                "home_path": home_path,
                "server_version": str(connection.get_extra_info(
                    "server_version", "")),
            })
            await self._serve_requests()
        except UnknownHostKey as exc:
            self.state_changed.emit("等待确认主机密钥")
            self.host_key_required.emit(exc.candidate)
        except HostKeyChangedError as exc:
            self.state_changed.emit("主机密钥已变化")
            self.error_occurred.emit(
                "服务器主机密钥已变化，已拒绝 SFTP 连接。\n"
                "旧指纹：{}\n新指纹：{}".format(
                    exc.expected, exc.actual))
        except (asyncio.CancelledError, GeneratorExit):
            raise
        except Exception as exc:
            if self._stop_requested.is_set():
                return
            self.state_changed.emit("连接失败")
            self.error_occurred.emit(self._friendly_error(exc))
        finally:
            await self._close_transport(sftp, connection)
            self._sftp = None
            self._connection = None
            self._owner_maps = ({}, {})
            self.disconnected.emit({
                "host_id": self._host_id,
                "summary": "SFTP 已断开",
            })

    async def _serve_requests(self):
        while not self._stop_event.is_set():
            get_task = asyncio.create_task(self._queue.get())
            stop_task = asyncio.create_task(self._stop_event.wait())
            done, pending = await asyncio.wait(
                {get_task, stop_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            if stop_task in done:
                get_task.cancel()
                await asyncio.gather(get_task, return_exceptions=True)
                return
            request_id, action, kwargs = get_task.result()
            operation = asyncio.create_task(self._execute(
                request_id, action, kwargs))
            stop_wait = asyncio.create_task(self._stop_event.wait())
            done, pending = await asyncio.wait(
                {operation, stop_wait},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            if stop_wait in done:
                operation.cancel()
                await asyncio.gather(operation, return_exceptions=True)
                return
            try:
                operation.result()
            except asyncio.CancelledError:
                return

    async def _execute(self, request_id, action, kwargs):
        try:
            handler = getattr(self, "_op_{}".format(action), None)
            if handler is None:
                raise RemoteSFTPError("不支持的 SFTP 操作。")
            result = await handler(request_id, **kwargs)
            self.request_finished.emit(request_id, result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.request_failed.emit(request_id, self._friendly_error(exc))

    async def _read_owner_file(self, path):
        try:
            async with self._sftp.open(path, "rb") as remote:
                data = await asyncio.wait_for(remote.read(1024 * 1024), 2.0)
        except (asyncio.TimeoutError, asyncssh.SFTPError, OSError):
            return ""
        try:
            return bytes(data).decode("utf-8", errors="replace")
        except (TypeError, ValueError):
            return ""

    async def _load_owner_maps(self):
        self._owner_maps = ({}, {})
        try:
            passwd_text, group_text = await asyncio.gather(
                self._read_owner_file("/etc/passwd"),
                self._read_owner_file("/etc/group"),
            )
        except Exception:
            return
        self._owner_maps = _parse_owner_maps(passwd_text, group_text)

    async def _op_listdir(self, _request_id, *, path):
        entries = []
        async for item in self._sftp.scandir(path):
            if item.filename in (".", ".."):
                continue
            entries.append(_entry_from_name(
                path, item, self._owner_maps))
        entries.sort(key=lambda item: (not item.is_dir, item.name.casefold()))
        return entries

    async def _op_stat(self, _request_id, *, path):
        attrs = await self._sftp.lstat(path)
        return _entry_from_stat(path, attrs, self._owner_maps)

    async def _op_stat_optional(self, _request_id, *, path):
        try:
            attrs = await self._sftp.lstat(path)
        except asyncssh.SFTPNoSuchFile:
            return None
        return _entry_from_stat(path, attrs, self._owner_maps)

    async def _op_mkdir(self, _request_id, *, path, mode):
        await self._sftp.mkdir(path, attrs=asyncssh.SFTPAttrs(
            permissions=mode))
        return {"path": path}

    async def _op_rename(self, _request_id, *, old_path, new_path):
        await self._sftp.rename(old_path, new_path)
        return {"old_path": old_path, "new_path": new_path}

    async def _op_remove(self, _request_id, *, path, is_dir):
        if is_dir:
            await self._sftp.rmdir(path)
        else:
            await self._sftp.remove(path)
        return {"path": path}

    async def _op_chmod(self, _request_id, *, path, mode):
        await self._sftp.chmod(path, mode)
        return {"path": path, "mode": mode}

    async def _op_read_bytes(
        self, _request_id, *, path, max_bytes,
    ):
        try:
            async with self._sftp.open(path, "rb") as remote:
                data = await remote.read(max_bytes + 1)
        except (asyncssh.SFTPError, OSError) as exc:
            raise RemoteSFTPError("无法读取远程文件：{}".format(exc)) from exc
        if len(data) > max_bytes:
            raise RemoteSFTPError(
                "远程文件超过内存读取上限 {} MiB。".format(
                    max_bytes // (1024 * 1024)))
        return bytes(data)

    async def _op_read_text(
        self, request_id, *, path, max_bytes,
    ):
        data = await self._op_read_bytes(
            request_id, path=path, max_bytes=max_bytes)
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RemoteSFTPError("远程文件不是 UTF-8 文本。") from exc

    async def _remove_remote_temp(self, path):
        try:
            await self._sftp.remove(path)
        except Exception:
            pass

    async def _replace_remote_file(self, temp_path, target_path):
        """Install a temp file without ever deleting the original first."""
        backup_path = None
        try:
            await self._sftp.lstat(target_path)
        except asyncssh.SFTPNoSuchFile:
            pass
        else:
            backup_path = posixpath.join(
                posixpath.dirname(target_path) or ".",
                ".{}.anhu-{}.bak".format(
                    posixpath.basename(target_path), secrets.token_hex(6)),
            )
            await self._sftp.rename(target_path, backup_path)
        try:
            await self._sftp.rename(temp_path, target_path)
        except Exception:
            if backup_path is not None:
                try:
                    await asyncio.shield(
                        self._sftp.rename(backup_path, target_path))
                except Exception as restore_error:
                    raise RemoteSFTPError(
                        "新文件安装失败，原文件仍保存在 {}，恢复失败：{}".format(
                            backup_path, restore_error)) from restore_error
            raise
        if backup_path is not None:
            await asyncio.shield(self._remove_remote_temp(backup_path))

    async def _op_write_bytes(self, _request_id, *, path, data):
        directory = posixpath.dirname(path) or "."
        temp_path = posixpath.join(
            directory,
            ".{}.anhu-{}.tmp".format(
                posixpath.basename(path), secrets.token_hex(6)),
        )
        try:
            async with self._sftp.open(temp_path, "wb") as remote:
                await remote.write(data)
            await self._replace_remote_file(temp_path, path)
        except (asyncio.CancelledError, Exception) as exc:
            await asyncio.shield(self._remove_remote_temp(temp_path))
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise RemoteSFTPError("无法写入远程文件：{}".format(exc)) from exc
        return {"path": path, "size": len(data)}

    async def _op_upload(
        self, request_id, *, local_path, remote_path,
    ):
        try:
            total = os.path.getsize(local_path)
        except OSError as exc:
            raise RemoteSFTPError("无法读取本地文件：{}".format(exc)) from exc
        directory = posixpath.dirname(remote_path) or "."
        temp_path = posixpath.join(
            directory,
            ".{}.anhu-{}.tmp".format(
                posixpath.basename(remote_path), secrets.token_hex(6)),
        )
        sent = 0
        try:
            with open(local_path, "rb") as local:
                async with self._sftp.open(temp_path, "wb") as remote:
                    while True:
                        chunk = local.read(_TRANSFER_CHUNK)
                        if not chunk:
                            break
                        await remote.write(chunk)
                        sent += len(chunk)
                        self.progress.emit(request_id, sent, total)
            await self._replace_remote_file(temp_path, remote_path)
        except (asyncio.CancelledError, Exception) as exc:
            await asyncio.shield(self._remove_remote_temp(temp_path))
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise RemoteSFTPError("上传失败：{}".format(exc)) from exc
        self.progress.emit(request_id, total, total)
        return {
            "local_path": local_path,
            "remote_path": remote_path,
            "size": total,
        }

    async def _op_download(
        self, request_id, *, remote_path, local_path,
    ):
        try:
            attrs = await self._sftp.stat(remote_path)
        except (asyncssh.SFTPError, OSError) as exc:
            raise RemoteSFTPError("无法读取远程文件信息：{}".format(exc)) from exc
        if stat_module.S_ISDIR(int(attrs.permissions or 0)):
            raise RemoteSFTPError("不能把目录作为单个文件下载。")
        total = int(attrs.size or 0)
        directory = os.path.dirname(local_path) or "."
        os.makedirs(directory, exist_ok=True)
        temp_path = os.path.join(
            directory,
            ".{}.anhu-{}.part".format(
                os.path.basename(local_path), secrets.token_hex(6)),
        )
        received = 0
        try:
            async with self._sftp.open(remote_path, "rb") as remote:
                with open(temp_path, "wb") as local:
                    while True:
                        chunk = await remote.read(_TRANSFER_CHUNK)
                        if not chunk:
                            break
                        local.write(chunk)
                        received += len(chunk)
                        self.progress.emit(request_id, received, total)
                    local.flush()
                    os.fsync(local.fileno())
            os.replace(temp_path, local_path)
        except (asyncio.CancelledError, Exception) as exc:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            if isinstance(exc, asyncio.CancelledError):
                raise
            if isinstance(exc, PermissionError):
                raise RemoteSFTPError(
                    "下载失败：目标文件“{}”无法覆盖，可能正被其他程序占用"
                    "或文件为只读。请关闭占用该文件的程序，或另存为"
                    "新文件名。".format(os.path.basename(local_path))
                ) from exc
            raise RemoteSFTPError("下载失败：{}".format(exc)) from exc
        self.progress.emit(request_id, received, total)
        return {
            "remote_path": remote_path,
            "local_path": local_path,
            "size": received,
        }

    async def _close_transport(self, sftp, connection):
        if sftp is not None:
            try:
                sftp.exit()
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
        if isinstance(error, (
            RemoteSSHError,
            RemoteStoreError,
            HostKeyChangedError,
        )):
            return str(error)
        if isinstance(error, asyncssh.PermissionDenied):
            return "SSH 认证失败，请检查用户名、密码、私钥或 SSH Agent。"
        if isinstance(error, (
            asyncssh.ConnectionLost,
            ConnectionResetError,
            ConnectionAbortedError,
            BrokenPipeError,
        )):
            return "SSH/SFTP 连接已中断。"
        if isinstance(error, (asyncio.TimeoutError, TimeoutError)):
            return "连接 SFTP 服务器超时。"
        text = str(error).strip()
        return text or "SFTP 操作失败。"


__all__ = [
    "RemoteFileEntry",
    "RemoteSFTPError",
    "SFTPWorker",
]

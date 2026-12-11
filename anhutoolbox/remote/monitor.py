# -*- coding: utf-8 -*-
"""Linux performance monitoring over a strict AsyncSSH connection."""

import asyncio
from dataclasses import asdict, dataclass, field
import re
import threading
import time

import asyncssh
from PySide6.QtCore import QThread, Signal

from .ssh import (
    HostKeyChangedError,
    RemoteSSHError,
    UnknownHostKey,
    open_strict_connection,
)
from .store import RemoteStoreError


_MAX_PROC_FILE = 1024 * 1024


class RemoteMonitorError(RemoteSSHError):
    """Linux monitoring failed."""


@dataclass(frozen=True)
class CpuCounters:
    total: int
    idle: int


@dataclass(frozen=True)
class NetworkCounters:
    interface: str
    received_bytes: int
    transmitted_bytes: int


@dataclass(frozen=True)
class DiskUsage:
    filesystem: str
    mount_point: str
    total_bytes: int
    used_bytes: int
    available_bytes: int
    percent: float


@dataclass(frozen=True)
class LinuxMetricSnapshot:
    captured_at: float
    hostname: str
    uptime_seconds: float
    load_1: float
    load_5: float
    load_15: float
    running_tasks: int
    total_tasks: int
    cpu_percent: float | None
    memory_total: int
    memory_available: int
    memory_used: int
    swap_total: int
    swap_used: int
    disks: tuple[DiskUsage, ...] = field(default_factory=tuple)
    networks: tuple[dict, ...] = field(default_factory=tuple)

    @property
    def memory_percent(self):
        if self.memory_total <= 0:
            return 0.0
        return self.memory_used * 100.0 / self.memory_total

    def as_dict(self):
        return asdict(self)


def parse_proc_stat(text):
    line = next(
        (item.strip() for item in str(text).splitlines()
         if item.strip().startswith("cpu ")),
        "",
    )
    if not line:
        raise RemoteMonitorError("/proc/stat 缺少 cpu 行。")
    fields = line.split()[1:]
    try:
        values = [max(0, int(value)) for value in fields[:8]]
    except ValueError as exc:
        raise RemoteMonitorError("/proc/stat 数值无效。") from exc
    if len(values) < 4:
        raise RemoteMonitorError("/proc/stat cpu 字段不足。")
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return CpuCounters(total=sum(values), idle=idle)


_MEMINFO_KEYS = {
    "MemTotal": "memory_total",
    "MemAvailable": "memory_available",
    "MemFree": "memory_free",
    "SwapTotal": "swap_total",
    "SwapFree": "swap_free",
}


def parse_meminfo(text):
    values = {}
    for line in str(text).splitlines():
        key, separator, rest = line.partition(":")
        if not separator or key not in _MEMINFO_KEYS:
            continue
        match = re.match(r"\s*(\d+)", rest)
        if match is None:
            raise RemoteMonitorError("/proc/meminfo {} 数值无效。".format(key))
        values[_MEMINFO_KEYS[key]] = int(match.group(1)) * 1024
    if "memory_total" not in values:
        raise RemoteMonitorError("/proc/meminfo 缺少 MemTotal。")
    total = values["memory_total"]
    available = values.get(
        "memory_available",
        max(0, values.get("memory_free", 0)),
    )
    available = min(total, max(0, available))
    swap_total = values.get("swap_total", 0)
    swap_free = min(swap_total, values.get("swap_free", 0))
    return {
        "memory_total": total,
        "memory_available": available,
        "memory_used": max(0, total - available),
        "swap_total": swap_total,
        "swap_used": max(0, swap_total - swap_free),
    }


def parse_loadavg(text):
    fields = str(text).split()
    if len(fields) < 4:
        raise RemoteMonitorError("/proc/loadavg 字段不足。")
    try:
        loads = [float(fields[index]) for index in range(3)]
        running, _, total = fields[3].partition("/")
        running_tasks = int(running)
        total_tasks = int(total)
    except (TypeError, ValueError) as exc:
        raise RemoteMonitorError("/proc/loadavg 数值无效。") from exc
    if min(loads) < 0 or running_tasks < 0 or total_tasks < running_tasks:
        raise RemoteMonitorError("/proc/loadavg 数值超出范围。")
    return {
        "load_1": loads[0],
        "load_5": loads[1],
        "load_15": loads[2],
        "running_tasks": running_tasks,
        "total_tasks": total_tasks,
    }


def parse_uptime(text):
    try:
        seconds = float(str(text).split()[0])
    except (IndexError, TypeError, ValueError) as exc:
        raise RemoteMonitorError("/proc/uptime 数值无效。") from exc
    if seconds < 0:
        raise RemoteMonitorError("/proc/uptime 不能为负数。")
    return seconds


def parse_net_dev(text):
    counters = {}
    for line in str(text).splitlines():
        name, separator, data = line.partition(":")
        if not separator:
            continue
        interface = name.strip()
        fields = data.split()
        if not interface or interface == "lo" or len(fields) < 9:
            continue
        try:
            received = int(fields[0])
            transmitted = int(fields[8])
        except ValueError as exc:
            raise RemoteMonitorError(
                "/proc/net/dev {} 数值无效。".format(interface)) from exc
        if received < 0 or transmitted < 0:
            raise RemoteMonitorError("/proc/net/dev 出现负数。")
        counters[interface] = NetworkCounters(
            interface=interface,
            received_bytes=received,
            transmitted_bytes=transmitted,
        )
    return counters


def parse_df_output(text):
    disks = []
    lines = str(text).splitlines()
    for line in lines[1:]:
        fields = line.split(None, 5)
        if len(fields) < 6:
            continue
        filesystem, blocks, used, available, percent_text, mount = fields
        try:
            block_count = int(blocks)
            used_count = int(used)
            available_count = int(available)
            percent = float(percent_text.rstrip("%"))
        except ValueError as exc:
            raise RemoteMonitorError("df 输出数值无效。") from exc
        disks.append(DiskUsage(
            filesystem=filesystem,
            mount_point=mount,
            total_bytes=block_count * 1024,
            used_bytes=used_count * 1024,
            available_bytes=available_count * 1024,
            percent=percent,
        ))
    return tuple(disks)


class LinuxMetricSampler:
    """Stateful parser that calculates CPU and network rates from deltas."""

    def __init__(self):
        self._previous_cpu = None
        self._previous_network = None
        self._previous_captured_at = None

    def build(
        self,
        *,
        hostname,
        proc_stat,
        meminfo,
        loadavg,
        uptime,
        net_dev,
        df_output,
        captured_at=None,
    ):
        captured = time.monotonic() if captured_at is None else float(
            captured_at)
        cpu = parse_proc_stat(proc_stat)
        network = parse_net_dev(net_dev)
        cpu_percent = None
        elapsed = None
        if self._previous_captured_at is not None:
            elapsed = max(0.0, captured - self._previous_captured_at)
        if self._previous_cpu is not None:
            total_delta = cpu.total - self._previous_cpu.total
            idle_delta = cpu.idle - self._previous_cpu.idle
            if total_delta > 0:
                cpu_percent = max(
                    0.0,
                    min(100.0, (total_delta - idle_delta) * 100.0
                        / total_delta),
                )
        network_rates = []
        for interface, current in sorted(network.items()):
            download_rate = 0.0
            upload_rate = 0.0
            previous = (
                self._previous_network.get(interface)
                if self._previous_network is not None else None
            )
            if previous is not None and elapsed is not None and elapsed > 0:
                download_rate = max(
                    0.0,
                    (current.received_bytes - previous.received_bytes)
                    / elapsed,
                )
                upload_rate = max(
                    0.0,
                    (current.transmitted_bytes - previous.transmitted_bytes)
                    / elapsed,
                )
            network_rates.append({
                "interface": interface,
                "received_bytes": current.received_bytes,
                "transmitted_bytes": current.transmitted_bytes,
                "download_bytes_per_second": download_rate,
                "upload_bytes_per_second": upload_rate,
            })
        memory = parse_meminfo(meminfo)
        load = parse_loadavg(loadavg)
        self._previous_cpu = cpu
        self._previous_network = network
        self._previous_captured_at = captured
        return LinuxMetricSnapshot(
            captured_at=captured,
            hostname=str(hostname),
            uptime_seconds=parse_uptime(uptime),
            load_1=load["load_1"],
            load_5=load["load_5"],
            load_15=load["load_15"],
            running_tasks=load["running_tasks"],
            total_tasks=load["total_tasks"],
            cpu_percent=cpu_percent,
            memory_total=memory["memory_total"],
            memory_available=memory["memory_available"],
            memory_used=memory["memory_used"],
            swap_total=memory["swap_total"],
            swap_used=memory["swap_used"],
            disks=parse_df_output(df_output),
            networks=tuple(network_rates),
        )


class LinuxMonitorWorker(QThread):
    """Polls fixed Linux metric sources without accepting shell input."""

    connected = Signal(object)
    snapshot = Signal(object)
    sample_error = Signal(str, int)
    host_key_required = Signal(object)
    state_changed = Signal(str)
    error_occurred = Signal(str)
    disconnected = Signal(object)

    def __init__(
        self,
        store,
        host_id,
        *,
        interval=2.0,
        connect_timeout=15.0,
        login_timeout=30.0,
        parent=None,
    ):
        super().__init__(parent)
        self._store = store
        self._host_id = str(host_id)
        self._interval = max(1.0, float(interval))
        self._connect_timeout = max(1.0, float(connect_timeout))
        self._login_timeout = max(1.0, float(login_timeout))
        self._loop = None
        self._stop_event = None
        self._stop_requested = threading.Event()
        self._consecutive_errors = 0
        self._thread_lock = threading.Lock()

    def force_stop(self):
        self._stop_requested.set()
        with self._thread_lock:
            stop_event = self._stop_event
            loop = self._loop
        self.requestInterruption()
        if stop_event is not None and loop is not None:
            try:
                loop.call_soon_threadsafe(stop_event.set)
                return
            except RuntimeError:
                pass

    def request_stop(self):
        self.force_stop()

    def run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._thread_lock:
            self._loop = loop
        try:
            loop.run_until_complete(self._run_monitor())
        except (asyncio.CancelledError, GeneratorExit):
            pass
        except Exception as exc:
            self.state_changed.emit("监控失败")
            self.error_occurred.emit(self._friendly_error(exc))
        finally:
            with self._thread_lock:
                self._loop = None
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                asyncio.set_event_loop(None)
                loop.close()

    async def _run_monitor(self):
        self._stop_event = asyncio.Event()
        if self._stop_requested.is_set():
            self._stop_event.set()
        connection = None
        sftp = None
        try:
            self.state_changed.emit("正在验证主机密钥")
            host = self._store.get_host(self._host_id)
            connection = await open_strict_connection(
                self._store,
                host,
                self._stop_event,
                connect_timeout=self._connect_timeout,
                login_timeout=self._login_timeout,
            )
            self.state_changed.emit("正在读取 Linux 指标")
            sftp = await connection.start_sftp_client()
            self.connected.emit({
                "host_id": host.id,
                "hostname": host.hostname,
                "port": host.port,
                "username": host.username,
            })
            self.state_changed.emit("监控中")
            sampler = LinuxMetricSampler()
            hostname = str(
                await self._read_remote(sftp, "/proc/sys/kernel/hostname")
            ).strip()
            while not self._stop_event.is_set():
                try:
                    snapshot = await self._sample(
                        connection, sftp, sampler, hostname)
                    self._consecutive_errors = 0
                    self.snapshot.emit(snapshot)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._consecutive_errors += 1
                    self.sample_error.emit(
                        self._friendly_error(exc),
                        self._consecutive_errors,
                    )
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=self._interval,
                    )
                except asyncio.TimeoutError:
                    continue
        except UnknownHostKey as exc:
            self.state_changed.emit("等待确认主机密钥")
            self.host_key_required.emit(exc.candidate)
        except HostKeyChangedError as exc:
            self.state_changed.emit("主机密钥已变化")
            self.error_occurred.emit(
                "服务器主机密钥已变化，已拒绝监控连接。\n"
                "旧指纹：{}\n新指纹：{}".format(
                    exc.expected, exc.actual))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.state_changed.emit("连接失败")
            self.error_occurred.emit(self._friendly_error(exc))
        finally:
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
            self.disconnected.emit({
                "host_id": self._host_id,
                "summary": "Linux 监控已停止",
            })

    async def _sample(self, connection, sftp, sampler, hostname):
        process = await connection.run(
            "df -P -k /",
            encoding=None,
            check=True,
        )
        df_output = bytes(process.stdout or b"").decode(
            "utf-8", "replace")
        return sampler.build(
            hostname=hostname,
            proc_stat=await self._read_remote(sftp, "/proc/stat"),
            meminfo=await self._read_remote(sftp, "/proc/meminfo"),
            loadavg=await self._read_remote(sftp, "/proc/loadavg"),
            uptime=await self._read_remote(sftp, "/proc/uptime"),
            net_dev=await self._read_remote(sftp, "/proc/net/dev"),
            df_output=df_output,
        )

    async def _read_remote(self, sftp, path):
        async with sftp.open(path, "rb") as remote:
            data = await remote.read(_MAX_PROC_FILE + 1)
        if len(data) > _MAX_PROC_FILE:
            raise RemoteMonitorError("{} 异常过大。".format(path))
        return bytes(data).decode("utf-8", "replace")

    @staticmethod
    def _friendly_error(error):
        if isinstance(error, (
            RemoteSSHError,
            RemoteStoreError,
            HostKeyChangedError,
        )):
            return str(error)
        if isinstance(error, asyncssh.PermissionDenied):
            return "SSH 认证失败，无法读取 Linux 监控指标。"
        if isinstance(error, (asyncssh.ConnectionLost, ConnectionError)):
            return "Linux 监控连接已中断。"
        text = str(error).strip()
        return text or "读取 Linux 监控指标失败。"


__all__ = [
    "CpuCounters",
    "DiskUsage",
    "LinuxMetricSampler",
    "LinuxMetricSnapshot",
    "LinuxMonitorWorker",
    "NetworkCounters",
    "RemoteMonitorError",
    "parse_df_output",
    "parse_loadavg",
    "parse_meminfo",
    "parse_net_dev",
    "parse_proc_stat",
    "parse_uptime",
]

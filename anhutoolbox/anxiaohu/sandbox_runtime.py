# -*- coding: utf-8 -*-
"""Windows AppContainer process boundary for 安小护 workspace commands.

The sandbox is intentionally fail-closed. A command is reported as contained
only after the child has been launched with an AppContainer security
capability and assigned to a kill-on-close Job Object.
"""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import uuid

from PySide6.QtCore import QObject, QProcess, QTimer, Signal


if os.name != "nt":
    raise ImportError("AppContainer 沙箱仅支持 Windows。")


_ERROR_INSUFFICIENT_BUFFER = 122
_ERROR_BROKEN_PIPE = 109
_ERROR_ALREADY_EXISTS = 183
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258
_STILL_ACTIVE = 259
_SEM_FAILCRITICALERRORS = 0x0001
_SEM_NOGPFAULTERRORBOX = 0x0002
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_SUSPENDED = 0x00000004
_CREATE_NO_WINDOW = 0x08000000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_STARTF_USESTDHANDLES = 0x00000100
_HANDLE_FLAG_INHERIT = 0x00000001
_DUPLICATE_SAME_ACCESS = 0x00000002
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
_SE_FILE_OBJECT = 1
_DACL_SECURITY_INFORMATION = 0x00000004
_SE_DACL_PROTECTED = 0x1000
_GRANT_ACCESS = 1
_TRUSTEE_IS_SID = 0
_TRUSTEE_IS_UNKNOWN = 0
_SUB_CONTAINERS_AND_OBJECTS_INHERIT = 0x03
_FILE_GENERIC_READ = 0x00120089
_FILE_GENERIC_WRITE = 0x00120116
_FILE_GENERIC_EXECUTE = 0x001200A0
_FILE_DELETE_CHILD = 0x00000040
_DELETE = 0x00010000
_WORKSPACE_ACCESS = (
    _FILE_GENERIC_READ
    | _FILE_GENERIC_WRITE
    | _FILE_GENERIC_EXECUTE
    | _FILE_DELETE_CHILD
    | _DELETE
)
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80
_INFINITE = 0xFFFFFFFF

_SAFE_INHERITED_ENVIRONMENT = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_ARCHITEW6432",
    "NUMBER_OF_PROCESSORS",
    "OS",
)


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_userenv = ctypes.WinDLL("userenv", use_last_error=True)


class SandboxError(RuntimeError):
    """Base error for sandbox setup and process failures."""


class SandboxUnavailable(SandboxError):
    """The operating system or current account cannot create a sandbox."""


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [
        ("StartupInfo", _STARTUPINFOW),
        ("lpAttributeList", wintypes.LPVOID),
    ]


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Sid", wintypes.LPVOID),
        ("Attributes", wintypes.DWORD),
    ]


class _SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", wintypes.LPVOID),
        ("Capabilities", ctypes.POINTER(_SID_AND_ATTRIBUTES)),
        ("CapabilityCount", wintypes.DWORD),
        ("Reserved", wintypes.DWORD),
    ]


class _TRUSTEE_W(ctypes.Structure):
    _fields_ = [
        ("pMultipleTrustee", wintypes.LPVOID),
        ("MultipleTrusteeOperation", wintypes.DWORD),
        ("TrusteeForm", wintypes.DWORD),
        ("TrusteeType", wintypes.DWORD),
        ("ptstrName", wintypes.LPVOID),
    ]


class _EXPLICIT_ACCESS_W(ctypes.Structure):
    _fields_ = [
        ("grfAccessPermissions", wintypes.DWORD),
        ("grfAccessMode", wintypes.DWORD),
        ("grfInheritance", wintypes.DWORD),
        ("Trustee", _TRUSTEE_W),
    ]


class _LARGE_INTEGER(ctypes.Union):
    _fields_ = [
        ("QuadPart", ctypes.c_longlong),
        ("LowPart", wintypes.DWORD),
        ("HighPart", wintypes.LONG),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", _LARGE_INTEGER),
        ("PerJobUserTimeLimit", _LARGE_INTEGER),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _configure_api():
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CreatePipe.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.POINTER(_SECURITY_ATTRIBUTES),
        wintypes.DWORD,
    ]
    _kernel32.CreatePipe.restype = wintypes.BOOL
    _kernel32.SetHandleInformation.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
    ]
    _kernel32.SetHandleInformation.restype = wintypes.BOOL
    _kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    _kernel32.ReadFile.restype = wintypes.BOOL
    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_SECURITY_ATTRIBUTES),
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.CreateJobObjectW.argtypes = [
        wintypes.LPVOID, wintypes.LPCWSTR,
    ]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = [
        wintypes.HANDLE, wintypes.HANDLE,
    ]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [
        wintypes.HANDLE, wintypes.UINT,
    ]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.InitializeProcThreadAttributeList.argtypes = [
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    _kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    _kernel32.UpdateProcThreadAttribute.argtypes = [
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.c_size_t,
        wintypes.LPVOID,
        ctypes.c_size_t,
        wintypes.LPVOID,
        wintypes.LPVOID,
    ]
    _kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    _kernel32.DeleteProcThreadAttributeList.argtypes = [wintypes.LPVOID]
    _kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.BOOL,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOW),
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    _kernel32.CreateProcessW.restype = wintypes.BOOL
    _kernel32.GetThreadErrorMode.argtypes = []
    _kernel32.GetThreadErrorMode.restype = wintypes.DWORD
    _kernel32.SetThreadErrorMode.argtypes = [
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.SetThreadErrorMode.restype = wintypes.BOOL
    _kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    _kernel32.ResumeThread.restype = wintypes.DWORD
    _kernel32.TerminateProcess.argtypes = [
        wintypes.HANDLE, wintypes.UINT,
    ]
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.WaitForSingleObject.argtypes = [
        wintypes.HANDLE, wintypes.DWORD,
    ]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    _kernel32.LocalFree.restype = wintypes.HLOCAL

    _advapi32.GetLengthSid.argtypes = [wintypes.LPVOID]
    _advapi32.GetLengthSid.restype = wintypes.DWORD
    _advapi32.ConvertSidToStringSidW.argtypes = [
        wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR),
    ]
    _advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    _advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID),
    ]
    _advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    _advapi32.GetSecurityDescriptorLength.argtypes = [wintypes.LPVOID]
    _advapi32.GetSecurityDescriptorLength.restype = wintypes.DWORD
    _advapi32.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.LPVOID,
    ]
    _advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD
    _advapi32.SetEntriesInAclW.argtypes = [
        wintypes.ULONG,
        ctypes.POINTER(_EXPLICIT_ACCESS_W),
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.LPVOID),
    ]
    _advapi32.SetEntriesInAclW.restype = wintypes.DWORD

    _userenv.CreateAppContainerProfile.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.POINTER(_SID_AND_ATTRIBUTES),
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID),
    ]
    _userenv.CreateAppContainerProfile.restype = ctypes.c_long
    _userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [
        wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPVOID),
    ]
    _userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
    _userenv.DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
    _userenv.DeleteAppContainerProfile.restype = ctypes.c_long
    _userenv.GetAppContainerFolderPath.argtypes = [
        wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPWSTR),
    ]
    _userenv.GetAppContainerFolderPath.restype = ctypes.c_long


_configure_api()


def _winerror(prefix, code=None):
    code = ctypes.get_last_error() if code is None else int(code)
    return "{}（Windows 错误 {}：{}）".format(
        prefix,
        code,
        ctypes.FormatError(code).strip(),
    )


def _copy_sid(sid_pointer):
    if not sid_pointer:
        raise SandboxUnavailable("AppContainer 未返回有效的 SID。")
    sid = int(sid_pointer.value or 0)
    length = int(_advapi32.GetLengthSid(wintypes.LPVOID(sid)))
    if length <= 0:
        raise SandboxUnavailable(
            _winerror("无法读取 AppContainer SID"))
    return ctypes.string_at(sid, length)


def _sid_text(sid_bytes):
    sid_buffer = (ctypes.c_ubyte * len(sid_bytes)).from_buffer_copy(sid_bytes)
    text = wintypes.LPWSTR()
    if not _advapi32.ConvertSidToStringSidW(
            ctypes.cast(sid_buffer, wintypes.LPVOID),
            ctypes.byref(text)):
        return ""
    try:
        return str(text.value or "")
    finally:
        _kernel32.LocalFree(text)


def _subst_executable():
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = Path(system_root) / "System32" / "subst.exe"
    if candidate.is_file():
        return str(candidate)
    found = shutil.which("subst")
    if found:
        return found
    raise SandboxUnavailable(
        "未找到 subst.exe，无法建立沙箱工作目录映射。")


def _candidate_drive_letters(reserved=()):
    reserved = {
        str(item or "").strip().upper().rstrip(":")
        for item in (reserved or ())
    }
    for code in range(ord("Z"), ord("C"), -1):
        letter = chr(code)
        if letter in reserved:
            continue
        try:
            exists = Path("{}:\\".format(letter)).exists()
        except OSError:
            exists = True
        if not exists:
            yield letter


def _run_subst(arguments, timeout=5):
    result = subprocess.run(
        [_subst_executable(), *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=timeout,
    )
    if result.returncode != 0:
        detail = (result.stderr or b"").decode(
            "utf-8", errors="replace").strip()
        raise SandboxUnavailable(
            "subst 失败（退出码 {}）：{}".format(
                result.returncode, detail or "未知错误"))


def _map_workspace_drive(root, reserved=()):
    """为 AppContainer 工作区创建临时盘符，避免 PowerShell 遍历祖先 ACL。"""

    last_error = ""
    for letter in _candidate_drive_letters(reserved):
        try:
            _run_subst(["{}:".format(letter), str(root)])
        except (OSError, subprocess.SubprocessError, SandboxUnavailable) as exc:
            last_error = str(exc)
            continue
        return letter
    raise SandboxUnavailable(
        "无法映射沙箱工作区盘符：{}".format(
            last_error or "没有可用盘符"))


def _unmap_workspace_drive(letter):
    letter = str(letter or "").strip().upper().rstrip(":")
    if not letter:
        return
    try:
        _run_subst(["{}:".format(letter), "/D"])
    except (OSError, subprocess.SubprocessError, SandboxUnavailable):
        pass


def _close_handle(handle):
    if handle:
        _kernel32.CloseHandle(handle)


class _DaclSnapshot:
    def __init__(self, blob, dacl_offset):
        self.blob = bytes(blob)
        self.buffer = (
            ctypes.c_ubyte * len(self.blob)).from_buffer_copy(self.blob)
        self.dacl_offset = dacl_offset

    @property
    def dacl(self):
        if self.dacl_offset is None:
            return None
        address = ctypes.addressof(self.buffer) + self.dacl_offset
        return wintypes.LPVOID(address)


class AppContainerProfile:
    """A stable per-user AppContainer profile and its SID."""

    def __init__(self, name="AnhuToolbox.AgentSandbox"):
        self.name = str(name or "").strip()
        if not self.name or len(self.name) > 128:
            raise SandboxUnavailable("AppContainer profile 名称无效。")
        self._sid_bytes = self._load_or_create_sid(self.name)
        self._sid_buffer = (
            ctypes.c_ubyte * len(self._sid_bytes)
        ).from_buffer_copy(self._sid_bytes)
        self.sid = _sid_text(self._sid_bytes)
        self.folder = self._folder_path()

    @classmethod
    def _load_or_create_sid(cls, name):
        pointer = wintypes.LPVOID()
        hr = int(_userenv.CreateAppContainerProfile(
            name,
            name,
            "AnhuToolbox Agent workspace sandbox",
            None,
            0,
            ctypes.byref(pointer),
        ))
        if hr == 0 and pointer:
            try:
                return _copy_sid(pointer)
            finally:
                _kernel32.LocalFree(pointer)
        if (hr & 0xFFFFFFFF) != 0x800700B7:
            raise SandboxUnavailable(
                "无法创建 AppContainer profile：0x{:08X}".format(
                    hr & 0xFFFFFFFF))
        pointer = wintypes.LPVOID()
        derived_hr = int(
            _userenv.DeriveAppContainerSidFromAppContainerName(
                name, ctypes.byref(pointer)))
        if derived_hr != 0 or not pointer:
            raise SandboxUnavailable(
                "无法派生已有 AppContainer profile 的 SID："
                "0x{:08X}".format(derived_hr & 0xFFFFFFFF))
        try:
            return _copy_sid(pointer)
        finally:
            _kernel32.LocalFree(pointer)

    def _folder_path(self):
        pointer = wintypes.LPWSTR()
        hr = int(_userenv.GetAppContainerFolderPath(
            self.sid, ctypes.byref(pointer)))
        if hr != 0 or not pointer.value:
            return ""
        try:
            return str(pointer.value)
        finally:
            _kernel32.LocalFree(pointer)

    @property
    def sid_pointer(self):
        return ctypes.cast(self._sid_buffer, wintypes.LPVOID)

    @staticmethod
    def delete(name):
        hr = int(_userenv.DeleteAppContainerProfile(
            str(name or "").strip()))
        if hr not in (0, 0x80070002, 0x80070003):
            raise SandboxUnavailable(
                "删除 AppContainer profile 失败：0x{:08X}".format(
                    hr & 0xFFFFFFFF))


class AppContainerSandbox:
    """Own one profile, bounded workspace DACL grants and process launches."""

    def __init__(self, profile_name="AnhuToolbox.AgentSandbox"):
        self.profile = AppContainerProfile(profile_name)
        self._grants = {}
        self._granted_access = {}
        self._drive_lock = threading.Lock()
        self._mapped_drives = set()
        self._lock = threading.RLock()
        self._closed = False
        self.profile_directories = self._prepare_profile_directories()
        self.temp_directory = self.profile_directories.get("temp", "")

    def _prepare_profile_directories(self):
        base = Path(self.profile.folder) if self.profile.folder else None
        if base is None or not str(base):
            raise SandboxUnavailable(
                "Windows 未返回 AppContainer profile 文件夹。")
        result = {}
        for key, name in (
                ("profile", "."),
                ("temp", "Temp"),
                ("local_app_data", "LocalAppData"),
                ("roaming_app_data", "RoamingAppData"),
                ("user_profile", "UserProfile")):
            path = base if name == "." else base / name
            try:
                path.mkdir(parents=True, exist_ok=True)
                result[key] = str(path.resolve())
            except OSError as exc:
                raise SandboxUnavailable(
                    "无法创建 AppContainer 用户目录 {}：{}".format(
                        key, exc)) from exc
        return result

    def metadata(self, *, status="contained", error=""):
        return {
            "backend": "appcontainer",
            "status": status,
            "profile": self.profile.name,
            "sid": self.profile.sid,
            "network_capabilities": [],
            "filesystem_scope": "workspace",
            "job_contained": status == "contained",
            "error": str(error or ""),
        }

    def ensure_workspace(self, root):
        return self._ensure_grant(root, _WORKSPACE_ACCESS)

    def acquire_workspace_drive(self, root):
        with self._drive_lock:
            if getattr(self, "_closed", False):
                raise SandboxUnavailable("AppContainer 沙箱已经关闭。")
            letter = _map_workspace_drive(root, self._mapped_drives)
            self._mapped_drives.add(letter)
        return letter, "{}:\\".format(letter)

    def release_workspace_drive(self, letter):
        letter = str(letter or "").strip().upper().rstrip(":")
        if not letter:
            return
        with self._drive_lock:
            if letter not in self._mapped_drives:
                return
            _unmap_workspace_drive(letter)
            self._mapped_drives.discard(letter)

    def _ensure_grant(self, root, requested_access):
        if self._closed:
            raise SandboxUnavailable("AppContainer 沙箱已经关闭。")
        root_path = Path(str(root or "").strip())
        try:
            root_path = root_path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise SandboxUnavailable(
                "沙箱工作区不存在或无法解析：{}".format(exc)) from exc
        if not root_path.is_dir():
            raise SandboxUnavailable("沙箱工作区不是目录。")
        canonical = str(root_path)
        with self._lock:
            current_access = self._granted_access.get(canonical, 0)
            desired_access = current_access | int(requested_access)
            if desired_access == current_access:
                return canonical
            snapshot = self._grants.get(canonical)
            if snapshot is None:
                snapshot = self._snapshot_dacl(root_path)
            self._grant_access(root_path, snapshot, desired_access)
            self._grants[canonical] = snapshot
            self._granted_access[canonical] = desired_access
        return canonical

    def _snapshot_dacl(self, root):
        path = str(root)
        security_descriptor = wintypes.LPVOID()
        old_dacl = wintypes.LPVOID()
        rc = int(_advapi32.GetNamedSecurityInfoW(
            path,
            _SE_FILE_OBJECT,
            _DACL_SECURITY_INFORMATION,
            None,
            None,
            ctypes.byref(old_dacl),
            None,
            ctypes.byref(security_descriptor),
        ))
        if rc != 0:
            raise SandboxUnavailable(
                _winerror("无法读取工作区 ACL", rc))
        try:
            length = int(_advapi32.GetSecurityDescriptorLength(
                security_descriptor))
            base = int(security_descriptor.value)
            dacl_offset = (
                int(old_dacl.value) - base
                if old_dacl.value else None
            )
            snapshot = _DaclSnapshot(
                ctypes.string_at(security_descriptor, length),
                dacl_offset,
            )
        finally:
            _kernel32.LocalFree(security_descriptor)

        return snapshot

    def _grant_access(self, root, snapshot, access_bits):
        path = str(root)
        access = _EXPLICIT_ACCESS_W()
        access.grfAccessPermissions = int(access_bits)
        access.grfAccessMode = _GRANT_ACCESS
        access.grfInheritance = _SUB_CONTAINERS_AND_OBJECTS_INHERIT
        access.Trustee.pMultipleTrustee = None
        access.Trustee.MultipleTrusteeOperation = 0
        access.Trustee.TrusteeForm = _TRUSTEE_IS_SID
        access.Trustee.TrusteeType = _TRUSTEE_IS_UNKNOWN
        access.Trustee.ptstrName = self.profile.sid_pointer
        new_dacl = wintypes.LPVOID()
        rc = int(_advapi32.SetEntriesInAclW(
            1,
            ctypes.byref(access),
            snapshot.dacl,
            ctypes.byref(new_dacl),
        ))
        if rc != 0:
            raise SandboxUnavailable(
                _winerror("无法构造 AppContainer ACL", rc))
        try:
            rc = int(_advapi32.SetNamedSecurityInfoW(
                path,
                _SE_FILE_OBJECT,
                _DACL_SECURITY_INFORMATION,
                None,
                None,
                new_dacl,
                None,
            ))
            if rc != 0:
                raise SandboxUnavailable(
                    _winerror("无法授予 AppContainer 工作区权限", rc))
        finally:
            _kernel32.LocalFree(new_dacl)

    def restore_workspace(self, root):
        canonical = str(Path(root).resolve())
        with self._lock:
            snapshot = self._grants.pop(canonical, None)
            self._granted_access.pop(canonical, None)
        if snapshot is None:
            return
        rc = int(_advapi32.SetNamedSecurityInfoW(
            canonical,
            _SE_FILE_OBJECT,
            _DACL_SECURITY_INFORMATION,
            None,
            None,
            snapshot.dacl,
            None,
        ))
        if rc == 2:
            return
        if rc != 0:
            raise SandboxUnavailable(
                _winerror("无法恢复工作区 ACL", rc))

    def create_process(self, root, environment=None, parent=None):
        return SandboxProcess(self, str(root), environment, parent=parent)

    def close(self):
        if self._closed:
            return
        self._closed = True
        errors = []
        for root in list(self._grants):
            try:
                self.restore_workspace(root)
            except (OSError, SandboxError) as exc:
                errors.append(str(exc))
        self._grants.clear()
        self._granted_access.clear()
        with self._drive_lock:
            leftover = list(self._mapped_drives)
            for letter in leftover:
                _unmap_workspace_drive(letter)
            self._mapped_drives.clear()
        if errors:
            raise SandboxUnavailable("；".join(errors))


def _environment_block(overrides, profile_directories):
    environment = {
        key: os.environ[key]
        for key in _SAFE_INHERITED_ENVIRONMENT
        if key in os.environ
    }
    profile_directories = dict(profile_directories or {})
    temp_directory = str(profile_directories.get("temp") or "")
    local_app_data = str(
        profile_directories.get("local_app_data") or "")
    roaming_app_data = str(
        profile_directories.get("roaming_app_data") or "")
    user_profile = str(profile_directories.get("user_profile") or "")
    if temp_directory:
        environment.update({
            "TEMP": temp_directory,
            "TMP": temp_directory,
        })
    if local_app_data:
        environment["LOCALAPPDATA"] = local_app_data
    if roaming_app_data:
        environment["APPDATA"] = roaming_app_data
    if user_profile:
        environment.update({
            "USERPROFILE": user_profile,
            "HOME": user_profile,
        })
        drive, tail = os.path.splitdrive(user_profile)
        environment.update({
            "HOMEDRIVE": drive,
            "HOMEPATH": tail or "\\",
        })
    for raw_key, value in (overrides or {}).items():
        key = str(raw_key or "")
        if (
                not key
                or "=" in key
                or "\x00" in key
                or not (
                    key in _SAFE_INHERITED_ENVIRONMENT
                    or key.startswith("ANHU_AGENT_")
                )
        ):
            continue
        environment[key] = str(value or "")
    lines = [
        "{}={}".format(key, value)
        for key, value in sorted(
            environment.items(), key=lambda item: item[0].casefold())
        if "\x00" not in str(key) and "\x00" not in str(value)
    ]
    text = "\x00".join(lines) + "\x00\x00"
    return (ctypes.c_wchar * len(text))(*text)


class SandboxProcess(QObject):
    """QProcess-compatible façade for a native AppContainer child."""

    finished = Signal(int, int)
    errorOccurred = Signal(int)
    readyReadStandardOutput = Signal()
    readyReadStandardError = Signal()

    def __init__(self, sandbox, root, environment=None, parent=None):
        super().__init__(parent)
        self._sandbox = sandbox
        self._root = str(root)
        self._environment = dict(environment or {})
        self._mapped_drive = ""
        self._process_handle = None
        self._thread_handle = None
        self._job_handle = None
        self._read_handle = None
        self._attribute_list = None
        self._attribute_list_buffer = None
        self._stdout_thread = None
        self._stdout_lock = threading.Lock()
        self._stdout_bytes = bytearray()
        self._pending_bytes = bytearray()
        self._reader_done = threading.Event()
        self._state = QProcess.ProcessState.NotRunning
        self._exit_code = -1
        self._pid = 0
        self._error = ""
        self._finalize_after = 0.0
        self._finish_emitted = False
        self._terminate_requested = False
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(35)
        self._poll_timer.timeout.connect(self._poll)
        self._metadata = self._sandbox.metadata(
            status="starting", error="")

    @property
    def sandbox_metadata(self):
        return dict(self._metadata)

    def start(self, program, arguments=()):
        if self._state != QProcess.ProcessState.NotRunning:
            raise SandboxError("进程已经启动。")
        program = str(program or "").strip()
        if not program or not Path(program).is_file():
            raise SandboxUnavailable("沙箱程序不存在：{}".format(program))
        root = self._sandbox.ensure_workspace(self._root)
        read_handle = wintypes.HANDLE()
        write_handle = wintypes.HANDLE()
        nul_handle = wintypes.HANDLE()
        process_info = _PROCESS_INFORMATION()
        job_handle = wintypes.HANDLE()
        attribute_buffer = None
        try:
            drive_letter, current_directory = (
                self._sandbox.acquire_workspace_drive(root))
            self._mapped_drive = drive_letter
            attributes = _SECURITY_ATTRIBUTES()
            attributes.nLength = ctypes.sizeof(_SECURITY_ATTRIBUTES)
            attributes.lpSecurityDescriptor = None
            attributes.bInheritHandle = True
            if not _kernel32.CreatePipe(
                    ctypes.byref(read_handle),
                    ctypes.byref(write_handle),
                    ctypes.byref(attributes),
                    0):
                raise SandboxUnavailable(
                    _winerror("无法创建沙箱输出管道"))
            if not _kernel32.SetHandleInformation(
                    read_handle, _HANDLE_FLAG_INHERIT, 0):
                raise SandboxUnavailable(
                    _winerror("无法限制输出管道继承"))
            nul_handle = _kernel32.CreateFileW(
                "NUL",
                _GENERIC_READ,
                1 | 2,
                ctypes.byref(attributes),
                _OPEN_EXISTING,
                _FILE_ATTRIBUTE_NORMAL,
                None,
            )
            if not nul_handle or nul_handle == wintypes.HANDLE(-1).value:
                raise SandboxUnavailable(_winerror("无法打开空输入设备"))

            size = ctypes.c_size_t()
            _kernel32.InitializeProcThreadAttributeList(
                None, 2, 0, ctypes.byref(size))
            if not size.value:
                raise SandboxUnavailable(
                    _winerror("无法计算进程属性大小"))
            attribute_buffer = ctypes.create_string_buffer(size.value)
            attribute_list = ctypes.cast(
                attribute_buffer, wintypes.LPVOID)
            if not _kernel32.InitializeProcThreadAttributeList(
                    attribute_list, 2, 0, ctypes.byref(size)):
                raise SandboxUnavailable(
                    _winerror("无法初始化进程属性"))
            capabilities = _SECURITY_CAPABILITIES()
            capabilities.AppContainerSid = (
                self._sandbox.profile.sid_pointer)
            capabilities.Capabilities = None
            capabilities.CapabilityCount = 0
            capabilities.Reserved = 0
            if not _kernel32.UpdateProcThreadAttribute(
                    attribute_list,
                    0,
                    _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                    ctypes.byref(capabilities),
                    ctypes.sizeof(capabilities),
                    None,
                    None):
                raise SandboxUnavailable(
                    _winerror("无法附加 AppContainer 安全能力"))
            inherited_handles = (wintypes.HANDLE * 2)(
                nul_handle, write_handle)
            if not _kernel32.UpdateProcThreadAttribute(
                    attribute_list,
                    0,
                    _PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                    ctypes.cast(
                        inherited_handles, wintypes.LPVOID),
                    ctypes.sizeof(inherited_handles),
                    None,
                    None):
                raise SandboxUnavailable(
                    _winerror("无法限制沙箱子进程继承句柄"))

            startup = _STARTUPINFOEXW()
            startup.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
            startup.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput = nul_handle
            startup.StartupInfo.hStdOutput = write_handle
            startup.StartupInfo.hStdError = write_handle
            startup.lpAttributeList = attribute_list

            environment = _environment_block(
                {
                    **self._environment,
                    "ANHU_AGENT_WORKSPACE": root,
                },
                self._sandbox.profile_directories,
            )
            command_line = subprocess.list2cmdline(
                [program] + [str(value) for value in arguments])
            command_buffer = ctypes.create_unicode_buffer(command_line)
            flags = (
                _EXTENDED_STARTUPINFO_PRESENT
                | _CREATE_SUSPENDED
                | _CREATE_NO_WINDOW
                | _CREATE_UNICODE_ENVIRONMENT
            )
            previous_error_mode = int(_kernel32.GetThreadErrorMode())
            quiet_mode = (
                previous_error_mode
                | _SEM_FAILCRITICALERRORS
                | _SEM_NOGPFAULTERRORBOX
            )
            quiet_mode_applied = bool(
                _kernel32.SetThreadErrorMode(quiet_mode, None))
            try:
                created = bool(_kernel32.CreateProcessW(
                    program,
                    command_buffer,
                    None,
                    None,
                    True,
                    flags,
                    ctypes.cast(environment, wintypes.LPVOID),
                    current_directory,
                    ctypes.cast(
                        ctypes.byref(startup),
                        ctypes.POINTER(_STARTUPINFOW)),
                    ctypes.byref(process_info)))
            finally:
                if quiet_mode_applied:
                    _kernel32.SetThreadErrorMode(
                        previous_error_mode, None)
            if not created:
                raise SandboxUnavailable(
                    _winerror("无法启动 AppContainer 进程"))

            job_handle = _kernel32.CreateJobObjectW(None, None)
            if not job_handle:
                raise SandboxUnavailable(
                    _winerror("无法创建进程 Job Object"))
            limits = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            limits.BasicLimitInformation.LimitFlags = (
                _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                | _JOB_OBJECT_LIMIT_PROCESS_MEMORY
                | _JOB_OBJECT_LIMIT_JOB_MEMORY
            )
            limits.BasicLimitInformation.ActiveProcessLimit = 64
            limits.ProcessMemoryLimit = 4 * 1024 * 1024 * 1024
            limits.JobMemoryLimit = 8 * 1024 * 1024 * 1024
            if not _kernel32.SetInformationJobObject(
                    job_handle,
                    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                    ctypes.byref(limits),
                    ctypes.sizeof(limits)):
                raise SandboxUnavailable(
                    _winerror("无法设置 Job Object 限制"))
            if not _kernel32.AssignProcessToJobObject(
                    job_handle, process_info.hProcess):
                raise SandboxUnavailable(
                    _winerror(
                        "无法把 AppContainer 进程加入 Job Object；"
                        "已拒绝在未受控状态下执行"))
            if int(_kernel32.ResumeThread(process_info.hThread)) == 0xFFFFFFFF:
                raise SandboxUnavailable(
                    _winerror("无法恢复 AppContainer 进程线程"))

            self._process_handle = process_info.hProcess
            self._thread_handle = process_info.hThread
            self._job_handle = job_handle
            self._read_handle = read_handle
            self._pid = int(process_info.dwProcessId)
            self._state = QProcess.ProcessState.Running
            self._metadata = self._sandbox.metadata()
            read_handle = self._read_handle
            self._stdout_thread = threading.Thread(
                target=self._read_output,
                args=(read_handle,),
                name="AnhuSandboxOutput-{}".format(self._pid),
                daemon=True,
            )
            self._stdout_thread.start()
            process_info = _PROCESS_INFORMATION()
            job_handle = wintypes.HANDLE()
            read_handle = wintypes.HANDLE()
            self._poll_timer.start()
        except Exception as exc:
            self._error = str(exc)
            self._state = QProcess.ProcessState.NotRunning
            if process_info.hProcess:
                _kernel32.TerminateProcess(process_info.hProcess, 1)
            if process_info.hThread:
                _close_handle(process_info.hThread)
            if process_info.hProcess:
                _close_handle(process_info.hProcess)
            if job_handle:
                _close_handle(job_handle)
            _close_handle(read_handle)
            _close_handle(write_handle)
            _close_handle(nul_handle)
            if attribute_buffer is not None:
                try:
                    _kernel32.DeleteProcThreadAttributeList(
                        ctypes.cast(
                            attribute_buffer, wintypes.LPVOID))
                except Exception:
                    pass
            self._release_workspace_drive()
            self._metadata = self._sandbox.metadata(
                status="failed", error=str(exc))
            raise SandboxError(str(exc)) from exc
        finally:
            _close_handle(write_handle)
            _close_handle(nul_handle)
            if attribute_buffer is not None:
                try:
                    _kernel32.DeleteProcThreadAttributeList(
                        ctypes.cast(
                            attribute_buffer, wintypes.LPVOID))
                except Exception:
                    pass

    def _read_output(self, read_handle):
        chunk = ctypes.create_string_buffer(65536)
        read = wintypes.DWORD()
        try:
            while True:
                if not _kernel32.ReadFile(
                        read_handle,
                        chunk,
                        len(chunk),
                        ctypes.byref(read),
                        None):
                    error = ctypes.get_last_error()
                    if error not in (_ERROR_BROKEN_PIPE, 6):
                        with self._stdout_lock:
                            if not self._error:
                                self._error = _winerror(
                                    "读取沙箱输出失败", error)
                    break
                if read.value == 0:
                    break
                with self._stdout_lock:
                    self._stdout_bytes.extend(
                        chunk.raw[:int(read.value)])
                    if len(self._stdout_bytes) > 4_000_000:
                        del self._stdout_bytes[:-4_000_000]
        finally:
            self._reader_done.set()

    def _drain_reader(self):
        with self._stdout_lock:
            data = bytes(self._stdout_bytes)
            self._stdout_bytes.clear()
        if data:
            self._pending_bytes.extend(data)
            self.readyReadStandardOutput.emit()
            self.readyReadStandardError.emit()

    def _poll(self):
        if self._process_handle is None:
            return
        self._drain_reader()
        wait = int(_kernel32.WaitForSingleObject(
            self._process_handle, 0))
        if wait == _WAIT_OBJECT_0:
            if not self._finalize_after:
                self._finalize_after = time.monotonic()
                if self._job_handle:
                    _kernel32.TerminateJobObject(self._job_handle, 0)
            if (
                    self._reader_done.is_set()
                    or time.monotonic() - self._finalize_after >= 0.5):
                self._finish()

    def _finish(self):
        if self._finish_emitted or self._process_handle is None:
            return
        self._drain_reader()
        exit_code = wintypes.DWORD()
        if not _kernel32.GetExitCodeProcess(
                self._process_handle, ctypes.byref(exit_code)):
            exit_code.value = 0xFFFFFFFF
        if int(exit_code.value) == _STILL_ACTIVE:
            exit_code.value = 0xFFFFFFFF
        raw_exit_code = int(exit_code.value)
        self._exit_code = int(ctypes.c_int(raw_exit_code).value)
        exit_status = 1 if raw_exit_code >= 0x80000000 else 0
        self._state = QProcess.ProcessState.NotRunning
        self._finalize_after = 0.0
        self._finish_emitted = True
        self._poll_timer.stop()
        self._release_handles()
        self.finished.emit(self._exit_code, exit_status)

    def _release_workspace_drive(self):
        letter = self._mapped_drive
        self._mapped_drive = ""
        if letter:
            self._sandbox.release_workspace_drive(letter)

    def _release_handles(self):
        _close_handle(self._read_handle)
        if self._job_handle:
            _kernel32.TerminateJobObject(self._job_handle, 0)
            _close_handle(self._job_handle)
        _close_handle(self._thread_handle)
        _close_handle(self._process_handle)
        self._read_handle = None
        self._job_handle = None
        self._thread_handle = None
        self._process_handle = None
        self._release_workspace_drive()

    def readAllStandardOutput(self):
        data = bytes(self._pending_bytes)
        self._pending_bytes.clear()
        return data

    def readAllStandardError(self):
        return b""

    def state(self):
        return self._state

    def errorString(self):
        return self._error

    def exitCode(self):
        return self._exit_code

    def processId(self):
        return self._pid

    def waitForStarted(self, _timeout=3000):
        return self._state == QProcess.ProcessState.Running

    def waitForFinished(self, timeout_ms=1000):
        deadline = time.monotonic() + max(0, int(timeout_ms)) / 1000.0
        while (
                self._state == QProcess.ProcessState.Running
                and time.monotonic() < deadline):
            self._poll()
            if self._state == QProcess.ProcessState.Running:
                time.sleep(0.01)
        if self._state == QProcess.ProcessState.Running:
            self.terminate()
            self._poll()
        return self._state == QProcess.ProcessState.NotRunning

    def terminate(self):
        self._terminate_requested = True
        if self._job_handle:
            _kernel32.TerminateJobObject(self._job_handle, 1)
        elif self._process_handle:
            _kernel32.TerminateProcess(self._process_handle, 1)

    def kill(self):
        self.terminate()

    def close_sandbox(self):
        if self._state == QProcess.ProcessState.Running:
            self.waitForFinished(1000)
        self._release_handles()


def probe(profile_name=None):
    """Create a disposable profile and verify AppContainer process launch."""

    name = profile_name or (
        "AnhuToolbox.SandboxProbe.{}".format(uuid.uuid4().hex[:12]))
    sandbox = None
    try:
        sandbox = AppContainerSandbox(name)
        base = Path(os.environ.get("TEMP") or ".").resolve()
        workspace = base / "anhu-appcontainer-probe-{}".format(
            uuid.uuid4().hex[:8])
        workspace.mkdir()
        try:
            process = sandbox.create_process(workspace)
            process.start(
                str(Path(os.environ.get("SystemRoot", r"C:\Windows"))
                    / "System32" / "cmd.exe"),
                ["/d", "/s", "/c", "echo appcontainer-ok"],
            )
            if not process.waitForFinished(5000):
                process.terminate()
                raise SandboxUnavailable("AppContainer 探针进程超时。")
            output = bytes(
                process.readAllStandardOutput()).decode(
                    "utf-8", errors="replace").strip()
            if output != "appcontainer-ok":
                raise SandboxUnavailable(
                    "AppContainer 探针输出异常：{!r}".format(output))
            process.close_sandbox()
            return {
                "ok": True,
                "backend": "appcontainer",
                "profile": name,
                "output": output,
            }
        finally:
            if workspace.exists():
                try:
                    workspace.rmdir()
                except OSError:
                    pass
    finally:
        if sandbox is not None:
            try:
                sandbox.close()
            finally:
                AppContainerProfile.delete(name)

# -*- coding: utf-8 -*-
"""Windows DPAPI protection for remote-host credentials."""

import base64
import ctypes
import os


_PREFIX = "dpapi-remote-v1:"
_ENTROPY = b"AnhuToolbox-remote-host-v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class RemoteSecretError(RuntimeError):
    """主机凭据无法安全加密或解密。"""


if os.name == "nt":
    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", ctypes.c_ulong),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]


def _blob(data):
    buffer = ctypes.create_string_buffer(data)
    return _DataBlob(
        len(data),
        ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)),
    ), buffer


def _crypt32():
    if os.name != "nt":
        raise RemoteSecretError("主机凭据加密仅支持 Windows")
    return ctypes.WinDLL("crypt32", use_last_error=True)


def _kernel32():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return kernel32


def _protect_bytes(raw, *, entropy=None, description):
    source, source_buffer = _blob(raw)
    entropy_value = None
    if entropy:
        entropy_value = _blob(entropy)
    output = _DataBlob()
    crypt32 = _crypt32()
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.c_wchar_p,
        ctypes.POINTER(_DataBlob), ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_ulong,
        ctypes.POINTER(_DataBlob),
    ]
    if not crypt32.CryptProtectData(
        ctypes.byref(source),
        description,
        ctypes.byref(entropy_value[0]) if entropy_value else None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(output),
    ):
        raise RemoteSecretError(
            "Windows DPAPI 加密失败：{}".format(
                ctypes.get_last_error()))
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        _kernel32().LocalFree(output.pbData)
        del source_buffer
        if entropy_value:
            del entropy_value


def protect_secret(text):
    raw = str(text if text is not None else "").encode("utf-8")
    protected = _protect_bytes(
        raw,
        entropy=_ENTROPY,
        description="AnhuToolbox remote credential",
    )
    return _PREFIX + base64.b64encode(protected).decode("ascii")


def protect_windows_credential_password(text):
    """Return a current-user DPAPI blob for an RDP profile password."""
    raw = str(text if text is not None else "").encode("utf-16-le")
    return _protect_bytes(
        raw,
        description="AnhuToolbox Windows Remote Desktop credential",
    )


def _unprotect_bytes(protected, *, entropy=None):
    source, source_buffer = _blob(protected)
    entropy_value = None
    if entropy:
        entropy_value = _blob(entropy)
    output = _DataBlob()
    crypt32 = _crypt32()
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.POINTER(_DataBlob), ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_ulong,
        ctypes.POINTER(_DataBlob),
    ]
    if not crypt32.CryptUnprotectData(
        ctypes.byref(source),
        None,
        ctypes.byref(entropy_value[0]) if entropy_value else None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(output),
    ):
        raise RemoteSecretError(
            "Windows DPAPI 解密失败，主机凭据可能由其他 Windows 用户创建")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        _kernel32().LocalFree(output.pbData)
        del source_buffer
        if entropy_value:
            del entropy_value


def unprotect_secret(value):
    text = str(value or "")
    if not text:
        return ""
    if not text.startswith(_PREFIX):
        raise RemoteSecretError("主机凭据不是受支持的 DPAPI 密文")
    try:
        protected = base64.b64decode(
            text[len(_PREFIX):], validate=True)
    except Exception as exc:
        raise RemoteSecretError("主机凭据密文格式错误") from exc
    return _unprotect_bytes(
        protected,
        entropy=_ENTROPY,
    ).decode("utf-8")


def unprotect_windows_credential_password(protected):
    """Decode a DPAPI RDP profile password for verification and migration."""
    return _unprotect_bytes(bytes(protected)).decode("utf-16-le")

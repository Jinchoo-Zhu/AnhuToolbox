# -*- coding: utf-8 -*-
"""安小护内嵌浏览器的纯 Python 参数与 URL 安全规则。"""

import ipaddress
import re
import socket
from urllib.parse import urlsplit, urlunsplit


class BrowserPolicyError(ValueError):
    pass


_MAX_URL_CHARS = 2048
_MAX_FILL_CHARS = 4000
_LOCAL_NAME_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home",
    ".home.arpa",
    ".corp",
)
_ELEMENT_REF = re.compile(r"e([1-9][0-9]{0,2})\Z")
_RESOURCE_SCHEMES = frozenset((
    "http", "https", "ws", "wss", "data", "blob",
))


def _public_ip(value):
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return bool(
        address.is_global
        and not address.is_multicast
        and not address.is_unspecified
        and not address.is_loopback
        and not address.is_link_local
        and not address.is_private
        and not address.is_reserved
    )


def _literal_host(host):
    """返回规范化 IP；不是 IP 字面量时返回 None。"""
    candidate = str(host or "").strip().strip("[]")
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        pass
    # Chromium 也接受 127.1、2130706433 等历史 IPv4 写法。
    try:
        packed = socket.inet_aton(candidate)
    except OSError:
        return None
    try:
        return str(ipaddress.ip_address(packed))
    except ValueError:
        return None


def _canonical_host(host):
    """把 Unicode 域名转换为 Chromium 使用的 ASCII 形式。"""
    host = str(host or "").strip().lower().rstrip(".")
    if not host:
        raise BrowserPolicyError("网址缺少有效域名。")
    if ":" in host:
        return host
    try:
        host = host.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as exc:
        raise BrowserPolicyError("网址域名格式无效。") from exc
    if not host or len(host) > 253:
        raise BrowserPolicyError("网址域名格式无效。")
    return host


def normalize_agent_url(value):
    """校验并规范化安小护可访问的网址，仅允许公网 HTTP(S)。"""
    text = str(value or "").strip()
    if not text:
        raise BrowserPolicyError("网址不能为空。")
    if len(text) > _MAX_URL_CHARS:
        raise BrowserPolicyError("网址不能超过 2048 个字符。")
    if any(ord(char) < 32 or char.isspace() for char in text):
        raise BrowserPolicyError("网址不能包含空白或控制字符。")
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise BrowserPolicyError("网址格式无效。") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise BrowserPolicyError("只允许访问 HTTP 或 HTTPS 网址。")
    if parts.username is not None or parts.password is not None:
        raise BrowserPolicyError("网址不能包含用户名或密码。")
    host = _canonical_host(parts.hostname)
    if "%" in host:
        raise BrowserPolicyError("网址域名不能包含转义字符。")
    local_name = (
        host == "localhost"
        or host.endswith(_LOCAL_NAME_SUFFIXES)
    )
    if local_name:
        raise BrowserPolicyError("安小护不能访问本机或局域网地址。")
    literal = _literal_host(host)
    if literal is not None and not _public_ip(literal):
        raise BrowserPolicyError("安小护不能访问本机或局域网地址。")
    if literal is None and host.isdigit():
        raise BrowserPolicyError("网址中的 IP 地址无效。")

    netloc = host
    if ":" in host and not host.startswith("["):
        netloc = "[{}]".format(host)
    if port is not None:
        netloc += ":{}".format(port)
    return urlunsplit((
        scheme,
        netloc,
        parts.path or "/",
        parts.query,
        parts.fragment,
    ))


def is_public_ip_address(value):
    """供异步 DNS 解析结果使用。"""
    return _public_ip(str(value or "").strip())


def is_allowed_resource_scheme(value):
    """网页子资源只允许网络协议和页面自生成的 data/blob。"""
    return str(value or "").strip().lower() in _RESOURCE_SCHEMES


def normalize_element_ref(value):
    text = str(value or "").strip().lower()
    if _ELEMENT_REF.fullmatch(text) is None:
        raise BrowserPolicyError("网页元素引用无效。")
    return text


def normalize_fill_text(value):
    text = str(value or "")
    if not text:
        raise BrowserPolicyError("填写内容不能为空。")
    if "\x00" in text:
        raise BrowserPolicyError("填写内容包含无效字符。")
    if len(text) > _MAX_FILL_CHARS:
        raise BrowserPolicyError(
            "填写内容不能超过 {} 个字符。".format(
                _MAX_FILL_CHARS))
    return text

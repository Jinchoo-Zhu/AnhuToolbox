"""极简 HTTP 传输层：仅依赖标准库 urllib，可注入假实现以便离线测试。

两个客户端（禅道 / 钉钉）都只通过 ``Transport`` 这个可调用对象发请求，
测试时传入 ``FakeTransport`` 即可完全不联网。
"""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping, NamedTuple, Optional

try:  # Python 3.8+
    from typing import Protocol
except ImportError:  # pragma: no cover - 兼容极老的解释器
    from typing_extensions import Protocol  # type: ignore[assignment]


class HttpResponse(NamedTuple):
    """统一的响应载体：状态码 + 原始字节。"""

    status: int
    body: bytes

    def json(self) -> Any:
        if not self.body:
            return {}
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"响应不是合法 JSON：{exc}") from exc


class Transport(Protocol):
    """传输层协议：任何符合该签名的可调用对象都能被客户端使用。

    真实实现是 :func:`urllib_transport`；测试里用假实现替换即可全程离线。
    """

    def __call__(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
        body: Optional[bytes | str] = None,
        timeout: float = 20.0,
        verify_ssl: bool = True,
    ) -> HttpResponse: ...


def build_ssl_context(verify_ssl: bool = True) -> ssl.SSLContext:
    if verify_ssl:
        return ssl.create_default_context()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def urllib_transport(
    method: str,
    url: str,
    *,
    headers: Optional[Mapping[str, str]] = None,
    body: Optional[bytes | str] = None,
    timeout: float = 20.0,
    verify_ssl: bool = True,
) -> HttpResponse:
    """真实网络传输。HTTP 错误码照常返回，交给上层决定语义。"""
    data: Optional[bytes]
    if isinstance(body, str):
        data = body.encode("utf-8")
    else:
        data = body

    request = urllib.request.Request(url, data=data, method=method.upper())
    for key, value in (headers or {}).items():
        request.add_header(key, value)

    try:
        with urllib.request.urlopen(
            request, timeout=timeout, context=build_ssl_context(verify_ssl)
        ) as response:
            return HttpResponse(response.status, response.read())
    except urllib.error.HTTPError as exc:  # 4xx/5xx 也要把正文带回来
        try:
            payload = exc.read() or b""
        except Exception:  # pragma: no cover - 读取失败时退化为空正文
            payload = b""
        return HttpResponse(exc.code, payload)
    except urllib.error.URLError as exc:
        raise RuntimeError(f"网络不可达：{exc.reason}（{url}）") from exc
    except TimeoutError as exc:  # pragma: no cover - 由 timeout 触发
        raise RuntimeError(f"请求超时（{timeout}s）：{url}") from exc


def encode_json(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def with_query(url: str, params: Mapping[str, Any]) -> str:
    """把参数追加到 URL（保留已有查询串）。值为 None 的键会被跳过。"""
    parts = [(k, v) for k, v in params.items() if v is not None]
    if not parts:
        return url
    query = urllib.parse.urlencode([(k, str(v)) for k, v in parts])
    joiner = "&" if urllib.parse.urlsplit(url).query else "?"
    return f"{url}{joiner}{query}"


def join_url(base: str, path: str) -> str:
    if not path:
        return base
    if path.startswith("http://") or path.startswith("https://"):
        return path
    return f"{base.rstrip('/')}/{path.lstrip('/')}"

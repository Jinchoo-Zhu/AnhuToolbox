"""钉钉自定义机器人客户端（纯标准库）。

能力：
    sign()            计算加签串（已按钉钉要求做 URL 编码）
    signed_url()      拼出带 timestamp / sign 的完整 webhook 地址
    build_payload()   构造 markdown 消息体
    DingTalkClient    发送消息，按配置自动重试，并把 errcode 翻译成人话

安全：不做任何"猜测式"重试——只有限流 / 系统繁忙 / 网络抖动 / 5xx 才重试，
加签错误这类配置问题立刻抛出，避免刷屏。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
import urllib.parse
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .config import Config
from .transport import HttpResponse, encode_json

logger = logging.getLogger(__name__)

# ---- 钉钉返回码 -----------------------------------------------------------
ERR_OK = 0
ERR_SIGN = 310000          # 加签校验失败 / 关键字不匹配
ERR_RATE_LIMIT = 130101    # 发送太快被限流
ERR_BUSY = -1              # 系统繁忙
ERR_IP_WHITELIST = 310001  # IP 不在白名单

# 可以重试的返回码（网络类错误 code 为 None，也重试）
RETRYABLE_CODES = frozenset({ERR_RATE_LIMIT, ERR_BUSY, 410100, 400101})

# 单条 markdown 正文的安全上限（钉钉文档约 20000 字节，中文占 3 字节，这里留足余量）
MAX_MARKDOWN_CHARS = 18000

# 重试退避上限（秒）
MAX_RETRY_DELAY = 8


class DingTalkError(RuntimeError):
    """钉钉推送失败。``code`` 为钉钉 errcode 或 HTTP 状态码，网络错误为 None。"""

    def __init__(self, message: str, code: Optional[int] = None) -> None:
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------
# 加签
# --------------------------------------------------------------------------
def sign(secret: str, timestamp_ms: int) -> str:
    """按钉钉要求计算签名：HmacSHA256(key=secret) of "timestamp\\nsecret"，再 Base64 + URL 编码。"""
    if not secret:
        return ""
    string_to_sign = f"{timestamp_ms}\n{secret}"
    digest = hmac.new(
        secret.encode("utf-8"),
        string_to_sign.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()
    return urllib.parse.quote_plus(base64.b64encode(digest).decode("utf-8"))


def signed_url(webhook: str, secret: str = "", timestamp_ms: int = 0) -> str:
    """在 webhook 后追加 timestamp / sign。

    注意：sign 本身已是 URL 编码后的值，这里不能再经过 urlencode，
    否则 ``+`` 会被二次编码成 ``%2B`` 导致校验失败。
    """
    if not secret:
        return webhook
    text = sign(secret, timestamp_ms)
    joiner = "&" if urllib.parse.urlsplit(webhook).query else "?"
    return f"{webhook}{joiner}timestamp={timestamp_ms}&sign={text}"


# --------------------------------------------------------------------------
# 消息体
# --------------------------------------------------------------------------
def build_payload(
    title: str,
    text: str,
    at_mobiles: Optional[Sequence[str]] = None,
    at_all: bool = False,
) -> Dict[str, Any]:
    """构造 markdown 消息体。"""
    mobiles: List[str] = [str(m).strip() for m in (at_mobiles or []) if str(m).strip()]
    return {
        "msgtype": "markdown",
        "markdown": {"title": title or "禅道提醒", "text": text},
        "at": {"atMobiles": mobiles, "isAtAll": bool(at_all)},
    }


def _safe_json(response: HttpResponse) -> Any:
    try:
        return response.json()
    except ValueError:
        body = getattr(response, "body", b"") or b""
        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="replace")
        return {"_raw": str(body)[:300]}


def _is_retryable(exc: DingTalkError) -> bool:
    code = exc.code
    if code is None:  # 网络抖动 / 超时
        return True
    if code in RETRYABLE_CODES:
        return True
    return 500 <= code < 600


# --------------------------------------------------------------------------
# 客户端
# --------------------------------------------------------------------------
class DingTalkClient:
    """钉钉群自定义机器人客户端。"""

    def __init__(
        self,
        config: Config,
        transport: Optional[Any] = None,
        *,
        clock: Optional[Any] = None,
        sleep: Optional[Any] = None,
    ) -> None:
        self.config = config
        if transport is None:
            from .transport import urllib_transport  # 延迟导入，便于离线测试

            transport = urllib_transport
        self.transport = transport
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._sleep = sleep or time.sleep

    # ---- 对外 ------------------------------------------------------------
    def send_markdown(
        self,
        title: str,
        text: str,
        *,
        at_mobiles: Optional[Sequence[str]] = None,
        at_all: Optional[bool] = None,
        inject_mentions: bool = True,
    ) -> Dict[str, Any]:
        """发送 markdown 消息，返回钉钉响应体；失败抛 :class:`DingTalkError`。"""
        if not self.config.dingtalk_webhook:
            raise DingTalkError("缺少 DINGTALK_WEBHOOK（钉钉群机器人地址）")

        mobiles = list(at_mobiles if at_mobiles is not None else self.config.dingtalk_at_mobiles)
        is_all = bool(self.config.dingtalk_at_all if at_all is None else at_all)

        body = text or ""
        if inject_mentions and mobiles:
            # markdown 里的 @ 只有在正文中出现手机号才会真正生效
            missing = [m for m in mobiles if m and m not in body]
            if missing:
                body = f"{body}\n\n" + " ".join(f"@{m}" for m in missing)
        if len(body) > MAX_MARKDOWN_CHARS:
            body = body[: MAX_MARKDOWN_CHARS - 24] + "\n\n…（内容过长已截断）"

        payload = build_payload(title, body, mobiles, is_all)

        attempts = max(0, int(self.config.dingtalk_retries)) + 1
        last_error: Optional[DingTalkError] = None
        for attempt in range(1, attempts + 1):
            try:
                return self._post(payload)
            except DingTalkError as exc:
                last_error = exc
                if attempt >= attempts or not _is_retryable(exc):
                    raise
                delay = min(MAX_RETRY_DELAY, 2 ** (attempt - 1))
                logger.warning(
                    "钉钉推送失败（第 %d/%d 次）：%s，%.0fs 后重试",
                    attempt,
                    attempts,
                    exc,
                    delay,
                )
                self._sleep(delay)
        raise last_error or DingTalkError("钉钉推送失败：未知原因")

    def send_text(self, content: str, at_mobiles: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """发送纯文本消息（用于自检）。"""
        if not self.config.dingtalk_webhook:
            raise DingTalkError("缺少 DINGTALK_WEBHOOK（钉钉群机器人地址）")
        mobiles = [str(m).strip() for m in (at_mobiles or []) if str(m).strip()]
        payload = {
            "msgtype": "text",
            "text": {"content": content},
            "at": {"atMobiles": mobiles, "isAtAll": False},
        }
        return self._post(payload)

    # ---- 内部 ------------------------------------------------------------
    def _post(self, payload: Mapping[str, Any]) -> Dict[str, Any]:
        url = signed_url(
            self.config.dingtalk_webhook,
            self.config.dingtalk_secret,
            self._clock(),
        )
        headers = {"Content-Type": "application/json"}
        body = encode_json(payload)
        try:
            response = self.transport(
                "POST",
                url,
                headers=headers,
                body=body,
                timeout=self.config.dingtalk_timeout,
            )
        except TypeError:
            # 兼容只接受 (method, url, headers, body) 的极简假 transport
            response = self.transport("POST", url, headers=headers, body=body)
        except RuntimeError as exc:
            raise DingTalkError(f"请求钉钉失败：{exc}") from exc

        status = int(getattr(response, "status", 0) or 0)
        data = _safe_json(response)
        if not (200 <= status < 300):
            raise DingTalkError(
                f"钉钉返回 HTTP {status}：{_short(data)}",
                code=status,
            )
        self._check(data)
        return data if isinstance(data, dict) else {"data": data}

    @staticmethod
    def _check(data: Any) -> None:
        """校验 errcode，把常见错误翻译成可操作提示。"""
        if not isinstance(data, Mapping):
            raise DingTalkError(f"钉钉返回结构异常：{data!r}")

        raw_code = data.get("errcode", ERR_OK)
        try:
            code = int(raw_code)
        except (TypeError, ValueError):
            code = -999
        if code == ERR_OK:
            return

        message = str(data.get("errmsg") or data.get("errmsg") or "未知错误")
        hints = {
            ERR_SIGN: "（加签校验失败：检查 DINGTALK_SECRET 是否与该机器人一致；若机器人用关键字校验则不要把 secret 当密钥）",
            ERR_RATE_LIMIT: "（发送太频繁被限流：调大 ZT_POLL_INTERVAL 或减少单次推送条数）",
            ERR_BUSY: "（钉钉系统繁忙，稍后重试）",
            ERR_IP_WHITELIST: "（出口 IP 不在机器人安全设置的白名单内）",
        }
        hint = hints.get(code, "")
        raise DingTalkError(f"钉钉返回错误 errcode={code}：{message}{hint}", code=code)


def _short(data: Any, limit: int = 200) -> str:
    text = " ".join(str(data).split())
    return text[:limit] + ("…" if len(text) > limit else "")

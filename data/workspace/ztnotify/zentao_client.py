"""禅道 REST API 客户端。

只做三件事：
    1. 认证：用账号密码换 token（也可直接配 token），并记住 token；
    2. 拉取：按 ``page`` / ``limit`` 分页抓 Bug / 任务 / 需求，自动识别响应信封；
    3. 映射：把每条记录交给 ``models.item_from_payload`` 统一成 ``Item``。

所有网络请求都经过可注入的 ``Transport``，因此离线单测只需传假实现。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from .config import Config
from .models import Item, item_from_payload
from .transport import HttpResponse, Transport, encode_json, join_url, with_query

logger = logging.getLogger(__name__)

# 禅道 REST 接口的固定入口
API_PREFIX = "/api.php/v1"
TOKEN_PATH = "/tokens"

# 类型 → 列表响应里可能出现的数组键名
LIST_KEYS: Dict[str, Sequence[str]] = {
    "bug": ("bugs", "data", "items", "list"),
    "task": ("tasks", "data", "items", "list"),
    "story": ("stories", "data", "items", "list"),
}

# 类型 → 全局列表接口路径（未限定 product 时使用）
GLOBAL_PATHS: Dict[str, str] = {
    "bug": "/bugs",
    "task": "/tasks",
    "story": "/stories",
}

# 类型 → 产品维度子路径（配置了 product_ids 时优先使用）
PRODUCT_PATHS: Dict[str, str] = {
    "bug": "/bugs",
    "task": "/bugs",  # 占位，实际任务走 execution 维度
    "story": "/stories",
}


class ZentaoError(RuntimeError):
    """禅道接口调用失败（认证失败、HTTP 错误、响应结构异常等）。"""


class ZentaoClient:
    """禅道 API 的最小可用封装。"""

    def __init__(
        self,
        config: Config,
        transport: Optional[Transport] = None,
        *,
        transport_factory: Optional[Any] = None,
    ) -> None:
        self.config = config
        if transport is None:
            if transport_factory is None:
                from .transport import urllib_transport as transport_factory  # 延迟导入
            transport = transport_factory
        self.transport: Transport = transport
        self._token: str = config.zentao_token or ""

    # ---- URL / 请求辅助 ---------------------------------------------------
    @property
    def base_url(self) -> str:
        return self.config.zentao_base_url.rstrip("/")

    def api_url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return join_url(self.base_url, f"{API_PREFIX}{path}")

    def _headers(self, with_token: bool = True) -> Dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if with_token and self._token:
            # 禅道 v1 支持 Token 头，也接受 Bearer 前缀
            headers["Token"] = self._token
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        payload: Optional[Any] = None,
        with_token: bool = True,
    ) -> HttpResponse:
        url = self.api_url(path)
        if params:
            url = with_query(url, params)
        body = encode_json(payload) if payload is not None else None
        try:
            response = self.transport(
                method,
                url,
                headers=self._headers(with_token),
                body=body,
                timeout=self.config.zentao_timeout,
                verify_ssl=self.config.zentao_verify_ssl,
            )
        except TypeError:
            # 兼容只接受 (method, url, headers, body) 的极简假 transport
            response = self.transport(method, url, headers=self._headers(with_token), body=body)
        except RuntimeError as exc:
            raise ZentaoError(f"请求禅道失败：{exc}") from exc
        return response

    # ---- 认证 ------------------------------------------------------------
    def login(self) -> str:
        """获取 token。已配置 ZT_TOKEN 时直接复用，不发起请求。"""
        if self.config.zentao_token:
            self._token = self.config.zentao_token
            logger.info("使用配置中的禅道 token（不重新登录）")
            return self._token

        if not (self.config.zentao_account and self.config.zentao_password):
            raise ZentaoError("缺少禅道凭据：请配置 ZT_TOKEN 或 ZT_ACCOUNT + ZT_PASSWORD")

        response = self._request(
            "POST",
            TOKEN_PATH,
            payload={
                "account": self.config.zentao_account,
                "password": self.config.zentao_password,
            },
            with_token=False,
        )
        self._raise_for_status(response, "登录禅道")

        data = _safe_json(response, "登录禅道")
        token = ""
        if isinstance(data, Mapping):
            token = str(data.get("token") or data.get("access_token") or "").strip()
            if not token and isinstance(data.get("data"), Mapping):
                token = str(data["data"].get("token") or "").strip()
        if not token:
            raise ZentaoError(f"登录响应中没有 token：{_short(response)}")

        self._token = token
        logger.info("禅道登录成功，token=%s", token[:4] + "***")
        return token

    def ensure_login(self) -> str:
        if not self._token:
            return self.login()
        return self._token

    # ---- 拉取 ------------------------------------------------------------
    def fetch_kind(self, kind: str, product_ids: Optional[Sequence[str]] = None) -> List[Item]:
        """拉取某一类型的全部条目（自动分页）。"""
        if kind not in GLOBAL_PATHS:
            raise ZentaoError(f"不支持的监控类型：{kind}")

        products = [str(p).strip() for p in (product_ids or self.config.product_ids) if str(p).strip()]
        # 任务按执行（execution）维度更准确；未配置时退回全局接口
        executions = [str(e).strip() for e in self.config.execution_ids if str(e).strip()]

        items: List[Item] = []
        if kind == "task" and executions:
            for execution_id in executions:
                items.extend(
                    self._fetch_paged(
                        kind,
                        f"/executions/{execution_id}/tasks",
                        extra_params=None,
                    )
                )
        elif kind in ("bug", "story") and products:
            for product_id in products:
                items.extend(
                    self._fetch_paged(kind, f"/products/{product_id}{PRODUCT_PATHS[kind]}")
                )
        else:
            items.extend(self._fetch_paged(kind, GLOBAL_PATHS[kind]))

        return _dedupe(items)

    def fetch_all(self, kinds: Optional[Iterable[str]] = None) -> List[Item]:
        """按配置的类型顺序拉取全部条目。"""
        wanted = list(kinds or self.config.monitor_kinds)
        self.ensure_login()
        collected: List[Item] = []
        for kind in wanted:
            try:
                batch = self.fetch_kind(kind)
            except ZentaoError as exc:
                # 单一类型失败不影响其它类型，但要留日志
                logger.warning("拉取 %s 失败：%s", kind, exc)
                continue
            logger.info("拉取 %s 完成，共 %d 条", kind, len(batch))
            collected.extend(batch)
        return collected

    def _fetch_paged(
        self,
        kind: str,
        path: str,
        extra_params: Optional[Mapping[str, Any]] = None,
    ) -> List[Item]:
        """沿页抓取，直到返回不足一页或达到 max_pages。"""
        page_size = max(1, self.config.zentao_page_size)
        page = 1
        results: List[Item] = []
        while page <= self.config.zentao_max_pages:
            params: Dict[str, Any] = {"page": page, "limit": page_size}
            if extra_params:
                params.update(extra_params)
            response = self._request("GET", path, params=params)
            self._raise_for_status(response, f"拉取 {kind} 第 {page} 页")
            records = _extract_records(response, kind)

            for payload in records:
                item = item_from_payload(kind, payload, self.base_url)
                if item is not None:
                    results.append(item)

            if len(records) < page_size:
                break
            page += 1
        return results

    # ---- 错误处理 --------------------------------------------------------
    @staticmethod
    def _raise_for_status(response: HttpResponse, action: str) -> None:
        status = int(getattr(response, "status", 0) or 0)
        if 200 <= status < 300:
            return
        hint = ""
        if status in (401, 403):
            hint = "（认证失败，请检查账号密码 / token）"
        elif status == 404:
            hint = "（接口不存在，请确认禅道版本支持 REST v1）"
        raise ZentaoError(f"{action}失败：HTTP {status}{hint} {_short(response)}")


# --------------------------------------------------------------------------
# 响应解析辅助
# --------------------------------------------------------------------------
def _safe_json(response: HttpResponse, action: str) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise ZentaoError(f"{action}返回的不是合法 JSON：{_short(response)}") from exc


def _short(response: HttpResponse, limit: int = 160) -> str:
    body = getattr(response, "body", b"") or b""
    if isinstance(body, str):
        text = body
    else:
        try:
            text = body.decode("utf-8", errors="replace")
        except Exception:  # pragma: no cover
            text = str(body)
    text = " ".join(text.split())
    return text[:limit] + ("…" if len(text) > limit else "")


def _extract_records(response: HttpResponse, kind: str) -> List[Mapping[str, Any]]:
    """从多种可能的响应信封里取出记录数组。

    兼容：
        {"page":1,"total":3,"bugs":[...]}      ← 禅道 v1 列表接口
        {"status":"success","data":[...]}      ← 部分封装
        {"data":{"bugs":[...]}}
        [...]                                  ← 直接就是数组
    """
    data = _safe_json(response, f"拉取 {kind}")

    if isinstance(data, list):
        return [row for row in data if isinstance(row, Mapping)]

    if not isinstance(data, Mapping):
        return []

    # 有些错误以 HTTP 200 + {"error": "..."} 返回
    error = data.get("error") or data.get("errors")
    if error and not any(key in data for key in LIST_KEYS[kind]):
        raise ZentaoError(f"禅道返回错误：{error}")

    for key in LIST_KEYS[kind]:
        value = data.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, Mapping)]

    nested = data.get("data")
    if isinstance(nested, Mapping):
        for key in LIST_KEYS[kind]:
            value = nested.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, Mapping)]
        # {"data":{"id":..}} 单条
        if "id" in nested:
            return [nested]

    if "id" in data:
        return [data]

    return []


def _dedupe(items: Iterable[Item]) -> List[Item]:
    """按 key 去重，保留首次出现的顺序。"""
    seen: Dict[str, Item] = {}
    for item in items:
        seen.setdefault(item.key, item)
    return list(seen.values())

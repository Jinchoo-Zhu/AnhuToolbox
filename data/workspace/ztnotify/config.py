"""配置加载。

取值优先级（后者覆盖前者）：
    默认值  <  .env 文件  <  进程环境变量  <  命令行参数

所有配置项都可以用环境变量给出，方便放进 Windows 计划任务 / 容器。
注意：本模块不读取任何第三方库，只依赖标准库。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence

TRUE_WORDS = {"1", "true", "yes", "y", "on", "是"}
FALSE_WORDS = {"0", "false", "no", "n", "off", "否"}

SUPPORTED_KINDS = ("bug", "task", "story")

DEFAULT_STATE_DB = "state/ztnotify.db"


# --------------------------------------------------------------------------
# 基础解析工具
# --------------------------------------------------------------------------
def parse_bool(raw: Optional[str], default: bool = False) -> bool:
    """宽松布尔解析：无法识别时回退默认值。"""
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if not text:
        return default
    if text in TRUE_WORDS:
        return True
    if text in FALSE_WORDS:
        return False
    return default


def parse_int(raw: Optional[str], default: int) -> int:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


def parse_float(raw: Optional[str], default: float) -> float:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return default


def parse_list(raw: Optional[object], default: Sequence[str] = ()) -> List[str]:
    """把 "a,b c;d" 或列表统一成去空白的字符串列表。"""
    if raw is None:
        return list(default)
    if isinstance(raw, (list, tuple, set)):
        return [str(item).strip() for item in raw if str(item).strip()]
    text = str(raw).strip()
    if not text:
        return list(default)
    parts = re.split(r"[,;、\s]+", text)
    return [part for part in parts if part]


def parse_env_file(path: str | os.PathLike[str]) -> Dict[str, str]:
    """解析 .env 文件。支持 # 注释、export 前缀、单双引号包裹。"""
    result: Dict[str, str] = {}
    file_path = Path(path)
    if not file_path.is_file():
        return result

    for raw_line in file_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            result[key.upper()] = value
    return result


class EnvSource:
    """配置读取器：把多份映射合并成大小写不敏感的取值入口。"""

    def __init__(self, mapping: Optional[Mapping[str, str]] = None) -> None:
        self._data: Dict[str, str] = {}
        for key, value in (mapping or {}).items():
            if value is None:
                continue
            self._data[str(key).upper()] = str(value)

    @classmethod
    def load(
        cls,
        env_file: Optional[str | os.PathLike[str]] = None,
        environ: Optional[Mapping[str, str]] = None,
        overrides: Optional[Mapping[str, str]] = None,
    ) -> "EnvSource":
        merged: Dict[str, str] = {}
        if env_file:
            merged.update(parse_env_file(env_file))
        for key, value in (environ if environ is not None else os.environ).items():
            if value is not None:
                merged[str(key).upper()] = str(value)
        for key, value in (overrides or {}).items():
            if value is not None:
                merged[str(key).upper()] = str(value)
        return cls(merged)

    # ---- 取值 ------------------------------------------------------------
    def get(self, key: str, default: Optional[str] = None) -> Optional[str]:
        return self._data.get(key.upper(), default)

    def raw(self, *keys: str, default: Optional[str] = None) -> Optional[str]:
        """按顺序尝试多个键名，返回第一个非空值。"""
        for key in keys:
            value = self._data.get(key.upper())
            if value not in (None, ""):
                return value
        return default

    def bool(self, key: str, default: bool = False) -> bool:
        return parse_bool(self._data.get(key.upper()), default)

    def int(self, key: str, default: int) -> int:
        return parse_int(self._data.get(key.upper()), default)

    def float(self, key: str, default: float) -> float:
        return parse_float(self._data.get(key.upper()), default)

    def list(self, key: str, default: Sequence[str] = ()) -> List[str]:
        return parse_list(self._data.get(key.upper()), default)

    def str(self, key: str, default: str = "") -> str:
        value = self._data.get(key.upper())
        return default if value is None else value.strip()


def mask_secret(value: str, keep: int = 4) -> str:
    """日志里隐藏密钥，仅保留首尾少量字符。"""
    if not value:
        return "(未配置)"
    text = str(value)
    if len(text) <= keep * 2:
        return "*" * len(text)
    return f"{text[:keep]}***{text[-keep:]}"


# --------------------------------------------------------------------------
# 配置对象
# --------------------------------------------------------------------------
@dataclass
class Config:
    """程序运行所需的全部配置。"""

    # 禅道
    zentao_base_url: str = ""
    zentao_account: str = ""
    zentao_password: str = ""
    zentao_token: str = ""
    zentao_verify_ssl: bool = True
    zentao_timeout: float = 20.0
    zentao_page_size: int = 100
    zentao_max_pages: int = 50
    product_ids: List[str] = field(default_factory=list)
    execution_ids: List[str] = field(default_factory=list)

    # 监控范围
    monitor_kinds: List[str] = field(default_factory=lambda: ["bug", "task"])
    only_assigned_to: List[str] = field(default_factory=list)
    ignore_statuses: List[str] = field(default_factory=lambda: ["closed"])

    # 钉钉
    dingtalk_webhook: str = ""
    dingtalk_secret: str = ""
    dingtalk_at_mobiles: List[str] = field(default_factory=list)
    dingtalk_at_all: bool = False
    dingtalk_timeout: float = 10.0
    dingtalk_retries: int = 2

    # 运行
    state_db: str = DEFAULT_STATE_DB
    poll_interval: int = 300
    max_items_per_message: int = 8
    max_messages_per_run: int = 5
    title_prefix: str = "禅道提醒"
    notify_on_baseline: bool = False
    log_level: str = "INFO"
    dry_run: bool = False

    # ---- 构建 ------------------------------------------------------------
    @classmethod
    def from_source(cls, source: EnvSource) -> "Config":
        config = cls()
        config.zentao_base_url = (
            source.raw("ZT_BASE_URL", "ZENTAO_BASE_URL", "ZENTAO_URL") or ""
        ).rstrip("/")
        config.zentao_account = source.raw("ZT_ACCOUNT", "ZENTAO_ACCOUNT") or ""
        config.zentao_password = source.raw("ZT_PASSWORD", "ZENTAO_PASSWORD") or ""
        config.zentao_token = source.raw("ZT_TOKEN", "ZENTAO_TOKEN") or ""
        config.zentao_verify_ssl = source.bool("ZT_VERIFY_SSL", True)
        config.zentao_timeout = source.float("ZT_TIMEOUT", 20.0)
        config.zentao_page_size = max(1, source.int("ZT_PAGE_SIZE", 100))
        config.zentao_max_pages = max(1, source.int("ZT_MAX_PAGES", 50))
        config.product_ids = source.list("ZT_PRODUCT_IDS")
        config.execution_ids = source.list("ZT_EXECUTION_IDS")

        kinds = source.list("ZT_MONITOR_KINDS", ["bug", "task"])
        config.monitor_kinds = _normalize_kinds(kinds)
        config.only_assigned_to = source.list("ZT_ONLY_ASSIGNED_TO")
        config.ignore_statuses = source.list("ZT_IGNORE_STATUSES", ["closed"])

        config.dingtalk_webhook = source.raw("DINGTALK_WEBHOOK", "DINGTALK_URL") or ""
        config.dingtalk_secret = source.raw("DINGTALK_SECRET") or ""
        config.dingtalk_at_mobiles = source.list("DINGTALK_AT_MOBILES")
        config.dingtalk_at_all = source.bool("DINGTALK_AT_ALL", False)
        config.dingtalk_timeout = source.float("DINGTALK_TIMEOUT", 10.0)
        config.dingtalk_retries = max(0, source.int("DINGTALK_RETRIES", 2))

        config.state_db = source.raw("ZT_STATE_DB", default=DEFAULT_STATE_DB) or DEFAULT_STATE_DB
        config.poll_interval = max(10, source.int("ZT_POLL_INTERVAL", 300))
        config.max_items_per_message = max(1, source.int("ZT_MAX_ITEMS_PER_MESSAGE", 8))
        config.max_messages_per_run = max(1, source.int("ZT_MAX_MESSAGES_PER_RUN", 5))
        config.title_prefix = source.str("ZT_TITLE_PREFIX", "禅道提醒")
        config.notify_on_baseline = source.bool("ZT_NOTIFY_ON_BASELINE", False)
        config.log_level = (source.str("ZT_LOG_LEVEL", "INFO") or "INFO").upper()
        config.dry_run = source.bool("ZT_DRY_RUN", False)
        return config

    @classmethod
    def load(
        cls,
        env_file: Optional[str | os.PathLike[str]] = None,
        environ: Optional[Mapping[str, str]] = None,
        overrides: Optional[Mapping[str, str]] = None,
    ) -> "Config":
        return cls.from_source(EnvSource.load(env_file, environ, overrides))

    # ---- 校验 ------------------------------------------------------------
    def validate(self, require_dingtalk: bool = True) -> List[str]:
        """返回问题列表；空列表表示配置可用。"""
        errors: List[str] = []
        if not self.zentao_base_url:
            errors.append("缺少 ZT_BASE_URL（例如 http://zentao.example.com）")
        elif not (self.zentao_base_url.startswith("http://") or self.zentao_base_url.startswith("https://")):
            errors.append(f"ZT_BASE_URL 必须以 http:// 或 https:// 开头，当前为 {self.zentao_base_url!r}")

        if not self.zentao_token and not (self.zentao_account and self.zentao_password):
            errors.append("需要 ZT_ACCOUNT + ZT_PASSWORD，或直接提供 ZT_TOKEN")

        if require_dingtalk and not self.dry_run:
            if not self.dingtalk_webhook:
                errors.append("缺少 DINGTALK_WEBHOOK（钉钉群机器人 webhook 地址）")
            elif "access_token=" not in self.dingtalk_webhook:
                errors.append("DINGTALK_WEBHOOK 看起来不是自定义机器人地址（应包含 access_token=）")
            if self.dingtalk_secret and self.dingtalk_at_all and not self.dingtalk_at_mobiles:
                # 只是提醒，不算错误
                pass

        if not self.monitor_kinds:
            errors.append("ZT_MONITOR_KINDS 不能为空，可选 bug,task,story")

        if self.max_items_per_message < 1:
            errors.append("ZT_MAX_ITEMS_PER_MESSAGE 必须 >= 1")

        return errors

    def state_db_path(self, base_dir: Optional[str | os.PathLike[str]] = None) -> Path:
        """把相对的状态库路径解析成绝对路径。"""
        path = Path(self.state_db)
        if not path.is_absolute() and base_dir is not None:
            path = Path(base_dir) / path
        return path

    def describe(self) -> str:
        """用于日志的安全摘要（不含明文密钥）。"""
        return (
            "配置摘要："
            f"zentao={self.zentao_base_url or '(未配置)'} "
            f"account={self.zentao_account or '(token 模式)'} "
            f"password={mask_secret(self.zentao_password)} "
            f"token={mask_secret(self.zentao_token, 3)} "
            f"products={self.product_ids or '[]'} "
            f"executions={self.execution_ids or '[]'} "
            f"kinds={self.monitor_kinds} "
            f"webhook={mask_secret(self.dingtalk_webhook, 8)} "
            f"secret={mask_secret(self.dingtalk_secret)} "
            f"at_mobiles={self.dingtalk_at_mobiles or '[]'} "
            f"db={self.state_db} "
            f"dry_run={self.dry_run}"
        )


def _normalize_kinds(kinds: Iterable[str]) -> List[str]:
    """过滤掉不支持的类型并去重，保留用户顺序。"""
    result: List[str] = []
    for kind in kinds:
        name = str(kind).strip().lower()
        if not name:
            continue
        if name not in SUPPORTED_KINDS:
            continue
        if name not in result:
            result.append(name)
    return result

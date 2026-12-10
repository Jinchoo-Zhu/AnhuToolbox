"""与平台无关的领域模型。

禅道的 Bug / 任务 / 需求 / 反馈等对象字段差异很大，统一映射为 ``Item``，
后续的格式化、去重、推送就只面对一种结构。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional

# 支持的监控类型：内部名 → 中文称呼
KIND_LABELS: Dict[str, str] = {
    "bug": "Bug",
    "task": "任务",
    "story": "需求",
}

# 事件类型
EVENT_NEW = "new"
EVENT_CHANGED = "changed"
EVENT_BASELINE = "baseline"

EVENT_LABELS: Dict[str, str] = {
    EVENT_NEW: "新增",
    EVENT_CHANGED: "变更",
    EVENT_BASELINE: "基线",
}

# 关注的字段 → 中文名。只有这些字段变化才产生「变更」事件，
# 避免禅道内部字段（编辑时间、备注计数等）抖动造成误报。
WATCHED_FIELDS: Dict[str, str] = {
    "status": "状态",
    "assigned_to": "指派给",
    "title": "标题",
    "severity": "严重程度",
    "pri": "优先级",
    "stage": "阶段",
    "deadline": "截止日期",
    "resolved_by": "由谁解决",
    "resolution": "解决方案",
}


@dataclass
class Item:
    """统一后的禅道条目。"""

    kind: str  # bug / task / story
    item_id: str
    title: str
    status: str = ""
    assigned_to: str = ""
    opened_by: str = ""
    opened_date: str = ""
    pri: str = ""
    severity: str = ""
    stage: str = ""
    deadline: str = ""
    resolved_by: str = ""
    resolution: str = ""
    project: str = ""
    url: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)

    # ---- 标识与指纹 ------------------------------------------------------
    @property
    def key(self) -> str:
        """全局唯一键：类型 + 编号。"""
        return f"{self.kind}:{self.item_id}"

    @property
    def kind_label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)

    @property
    def display_id(self) -> str:
        return f"{self.kind_label} #{self.item_id}"

    def field_value(self, name: str) -> str:
        value = getattr(self, name, "")
        if value is None:
            return ""
        return str(value).strip()

    @property
    def fingerprint(self) -> str:
        """关注字段的稳定哈希，用于判断是否发生变更。"""
        raw = "\x1f".join(
            f"{name}={self.field_value(name)}" for name in sorted(WATCHED_FIELDS)
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    def snapshot(self) -> Dict[str, str]:
        """当前关注字段的取值快照，用于生成变更摘要。"""
        return {name: self.field_value(name) for name in WATCHED_FIELDS}

    def title_with_status(self) -> str:
        parts = [self.title or "(无标题)"]
        if self.status:
            parts.append(f"[{self.status}]")
        return " ".join(parts)


@dataclass
class Change:
    """同一 Item 的两个版本之间的字段级差异。"""

    field: str
    label: str
    old: str
    new: str

    def render(self) -> str:
        return f"{self.label}：{self.old or '空'} → {self.new or '空'}"


@dataclass
class Event:
    """待通知事件。"""

    kind: str  # new / changed / baseline
    item: Item
    changes: list = field(default_factory=list)  # list[Change]

    @property
    def is_actionable(self) -> bool:
        """基线事件默认不推送，只入库。"""
        return self.kind in (EVENT_NEW, EVENT_CHANGED)

    @property
    def event_label(self) -> str:
        return EVENT_LABELS.get(self.kind, self.kind)


def diff_snapshots(old: Mapping[str, str], new: Mapping[str, str]) -> list:
    """比对两份快照，返回发生变化的字段列表（按 WATCHED_FIELDS 顺序）。"""
    changes = []
    for name, label in WATCHED_FIELDS.items():
        before = (old.get(name) or "").strip()
        after = (new.get(name) or "").strip()
        if before != after:
            changes.append(Change(field=name, label=label, old=before, new=after))
    return changes


def coerce_text(value: Any) -> str:
    """禅道字段可能是数字、None、字符串或 {"id":..,"name":..} 结构。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, Mapping):
        for key in ("realname", "name", "title", "id"):
            if key in value and value[key] not in (None, ""):
                return coerce_text(value[key])
        return ""
    if isinstance(value, (list, tuple)):
        return ",".join(filter(None, (coerce_text(v) for v in value)))
    return str(value)


def item_from_payload(kind: str, payload: Mapping[str, Any], base_url: str = "") -> Optional[Item]:
    """把禅道原始 JSON 映射成 ``Item``；缺少 id 的脏数据返回 None。"""
    if not isinstance(payload, Mapping):
        return None

    raw_id = payload.get("id")
    item_id = coerce_text(raw_id)
    if not item_id:
        return None

    title = coerce_text(
        payload.get("title")
        or payload.get("name")
        or payload.get("bugTitle")
    )

    item = Item(
        kind=kind,
        item_id=item_id,
        title=title,
        status=coerce_text(payload.get("status")),
        assigned_to=coerce_text(payload.get("assignedTo") if "assignedTo" in payload else payload.get("assigned_to")),
        opened_by=coerce_text(payload.get("openedBy") if "openedBy" in payload else payload.get("opened_by")),
        opened_date=coerce_text(payload.get("openedDate") if "openedDate" in payload else payload.get("opened_date")),
        pri=coerce_text(payload.get("pri") or payload.get("priority")),
        severity=coerce_text(payload.get("severity")),
        stage=coerce_text(payload.get("stage")),
        deadline=coerce_text(payload.get("deadline")),
        resolved_by=coerce_text(payload.get("resolvedBy") if "resolvedBy" in payload else payload.get("resolved_by")),
        resolution=coerce_text(payload.get("resolution")),
        project=coerce_text(payload.get("project") or payload.get("projectName") or payload.get("execution")),
    )

    if base_url:
        # 禅道详情页路由：bug-view / task-view / story-view
        item.url = f"{base_url.rstrip('/')}/{kind}-view-{item_id}.html"

    # 保留原始 id 字段，方便排查映射问题
    item.extra = {"raw_status": payload.get("status")}
    return item

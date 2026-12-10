"""事件 → 钉钉 markdown 文本。

钉钉自定义机器人限制：
    * markdown.text 建议不超过 20000 字节；
    * 单条消息内容过多会难以阅读，也会触发限流。

因此这里做两级拆分：
    1. 按配置的每批条数切分事件；
    2. 再按字符预算二次切分，保证任何一批都不会超长。

渲染只依赖 ``models`` 里的 ``Event`` / ``Item`` / ``Change``，不碰网络，
方便离线单测。
"""

from __future__ import annotations

from typing import Iterable, List, Sequence

from .config import Config
from .models import EVENT_BASELINE, Change, Event, Item

# 钉钉 markdown 正文的保守上限（字节）。
# 官方给的是 20000 字节，这里留出余量，避免加签/@ 额外开销导致超限。
MAX_TEXT_BYTES = 18000

# 单条事件里展示的变更字段数上限，避免一次改动刷屏
MAX_CHANGES_PER_ITEM = 6

KIND_ORDER: Sequence[str] = ("bug", "task", "story")


# --------------------------------------------------------------------------
# 单条渲染
# --------------------------------------------------------------------------
def _escape(text: str) -> str:
    """压平换行并去掉 markdown 里有歧义的连续空白。"""
    return " ".join(str(text or "").split())


def _item_link(item: Item) -> str:
    """标题渲染成链接；没有 url 时退回纯文本。"""
    title = _escape(item.title) or "(无标题)"
    if item.url:
        return f"[{title}]({item.url})"
    return title


def _detail_pairs(item: Item) -> List[str]:
    """取出有值的附加字段，渲染成 ``字段：值`` 片段。"""
    pairs: List[tuple[str, str]] = []
    if item.status:
        pairs.append(("状态", item.status))
    if item.assigned_to:
        pairs.append(("指派给", item.assigned_to))
    if item.pri:
        pairs.append(("优先级", item.pri))
    if item.severity:
        pairs.append(("严重程度", item.severity))
    if item.stage:
        pairs.append(("阶段", item.stage))
    if item.deadline:
        pairs.append(("截止", item.deadline))
    if item.resolved_by:
        pairs.append(("解决者", item.resolved_by))
    if item.resolution:
        pairs.append(("方案", item.resolution))
    return [(label, _escape(value)) for label, value in pairs if _escape(value)]


def render_event(event: Event) -> str:
    """把一个事件渲染成 markdown 片段（不含标题）。"""
    item = event.item
    lines: List[str] = []

    # 一级：事件类型 + 条目标识 + 标题链接
    if event.kind == EVENT_BASELINE:
        head = f"📌 {item.display_id}：{_item_link(item)}"
    elif event.kind == "new":
        head = f"🆕 {item.display_id}：{_item_link(item)}"
    elif event.kind == "changed":
        head = f"🔔 {item.display_id}：{_item_link(item)}"
    else:
        head = f"• {item.display_id}：{_item_link(item)}"
    lines.append(head)

    # 二级：变更明细优先展示，否则展示字段摘要
    changes: Sequence[Change] = list(event.changes or [])
    if changes:
        shown = changes[:MAX_CHANGES_PER_ITEM]
        for change in shown:
            lines.append(f"  - {_escape(change.render())}")
        hidden = len(changes) - len(shown)
        if hidden > 0:
            lines.append(f"  - …另有 {hidden} 项变更")
    else:
        details = _detail_pairs(item)
        if details:
            lines.append("  - " + " ｜ ".join(f"{k}：{v}" for k, v in details))

    if item.opened_by and not changes:
        lines.append(f"  - 创建者：{_escape(item.opened_by)}")

    return "\n".join(lines)


# --------------------------------------------------------------------------
# 标题与话题
# --------------------------------------------------------------------------
def compose_title(config: Config, events: Sequence[Event], part: int = 1, total: int = 1) -> str:
    """生成消息标题，形如 ``禅道提醒（2 条）``。"""
    prefix = (config.title_prefix or "禅道提醒").strip()
    count = len(events)
    kinds = {event.item.kind_label for event in events}
    kind_text = "/".join(sorted(kinds)) if kinds else ""
    title = f"{prefix}（{count} 条"
    if kind_text:
        title += f" · {kind_text}"
    title += "）"
    if total > 1:
        title += f" [{part}/{total}]"
    return title


# --------------------------------------------------------------------------
# 分批
# --------------------------------------------------------------------------
def _byte_len(text: str) -> int:
    return len(text.encode("utf-8"))


def chunk_events(
    events: Sequence[Event],
    max_items: int = 8,
    max_bytes: int = MAX_TEXT_BYTES,
) -> List[List[Event]]:
    """按「条数」和「字节预算」双重约束切分事件列表。

    先按条数成组，再逐条检查字节预算；单条自身就超预算时独立成组
    （宁可超一点点，也不丢掉事件）。
    """
    limit_items = max(1, int(max_items or 1))
    limit_bytes = max(512, int(max_bytes or MAX_TEXT_BYTES))

    batches: List[List[Event]] = []
    current: List[Event] = []
    current_bytes = 0

    for event in events:
        piece = render_event(event)
        piece_bytes = _byte_len(piece)

        overflow_count = len(current) >= limit_items
        overflow_bytes = current_bytes + piece_bytes > limit_bytes

        if current and (overflow_count or overflow_bytes):
            batches.append(current)
            current = []
            current_bytes = 0

        current.append(event)
        # 粗略计入换行分隔符
        current_bytes += piece_bytes + 2

    if current:
        batches.append(current)
    return batches


def build_messages(
    config: Config,
    events: Iterable[Event],
    *,
    max_items: int | None = None,
    max_bytes: int = MAX_TEXT_BYTES,
) -> List[dict]:
    """把事件渲染成待发送的消息列表。

    返回结构 ``[{"title": str, "text": str, "event_keys": [str, ...]}]``，
    调用方据此推送并在成功后按 ``event_keys`` 落库。

    ``max_items`` 默认取配置里的 ``max_items_per_message``，并受
    ``max_messages_per_run`` 限制总条数（多出的留到下一轮，避免限流）。
    """
    items = list(events)
    if not items:
        return []

    per_message = max_items if max_items is not None else config.max_items_per_message
    batches = chunk_events(items, max_items=per_message, max_bytes=max_bytes)

    limit_messages = max(1, int(getattr(config, "max_messages_per_run", 5) or 1))
    if len(batches) > limit_messages:
        batches = batches[:limit_messages]

    total = len(batches)
    messages: List[dict] = []
    for index, batch in enumerate(batches, start=1):
        body = "\n\n".join(render_event(event) for event in batch)
        messages.append(
            {
                "title": compose_title(config, batch, part=index, total=total),
                "text": body,
                "event_keys": [event.item.key for event in batch],
            }
        )
    return messages

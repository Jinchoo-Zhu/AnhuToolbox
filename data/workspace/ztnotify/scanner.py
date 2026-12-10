"""扫描编排：拉取 → 过滤 → 比对 → 去重 → 推送 → 入库。

一次 ``run_scan`` 就是一轮完整的巡检，职责边界很明确：

    1. 拉取：交给 ``zentao_client``，本模块不关心 HTTP 细节；
    2. 过滤：按 ``ignore_statuses`` / ``only_assigned_to`` 收敛范围；
    3. 比对：状态库里没有这条记录 → 新增；指纹不同 → 变更；否则忽略；
    4. 去重：事件键（类型 + 条目键 + 指纹）已推送过 → 跳过；
    5. 推送：交给 ``dingtalk``，成功后**才**写库，保证失败可重试；
    6. 入库：保存最新快照 + 记录推送流水。

关键的幂等设计：**先推送成功、再落库**。任何一条消息发送失败，它对应的事件
既不会写入 pushes，也不会更新 items 快照，因此下一轮巡检会自动重试，
不会丢告警、也不会重复刷屏。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from .config import Config
from .dingtalk import DingTalkClient, DingTalkError
from .formatter import build_messages, render_event
from .models import (
    EVENT_BASELINE,
    EVENT_CHANGED,
    EVENT_NEW,
    Event,
    Item,
    diff_snapshots,
)
from .store import StateStore
from .zentao_client import ZentaoClient

logger = logging.getLogger(__name__)

# meta 表中的键：记录首次基线完成时间
META_BASELINE_DONE = "baseline_done"
META_LAST_RUN = "last_run_at"


# --------------------------------------------------------------------------
# 结果对象
# --------------------------------------------------------------------------
@dataclass
class ScanResult:
    """一轮巡检的统计结果，供 CLI 打印与测试断言。

    字段全部是「一轮的视角」，不区分内部/外部命名，避免统计口径分叉。
    """

    fetched: int = 0
    filtered: int = 0
    baseline_count: int = 0
    new_count: int = 0
    changed_count: int = 0
    duplicate_skipped: int = 0
    message_count: int = 0
    message_batch_events: int = 0
    sent: int = 0
    deferred: int = 0
    pushed_keys: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    events: List[Event] = field(default_factory=list)
    messages: List[Dict[str, Any]] = field(default_factory=list)
    dry_run: bool = False
    first_run: bool = False

    # ---- 派生统计 --------------------------------------------------------
    @property
    def scanned(self) -> int:
        """本轮实际参与判定的条目数（过滤后）。"""
        return self.filtered

    @property
    def baseline_created(self) -> bool:
        """本轮是否刚建立首次基线。"""
        return bool(self.first_run) and self.baseline_count > 0

    @property
    def pushed_messages(self) -> int:
        """成功发出的消息条数。"""
        return self.sent

    @property
    def pushed_events(self) -> int:
        """成功推送并被记录的事件数。"""
        return len(self.pushed_keys)

    @property
    def failed_messages(self) -> int:
        """发送失败的消息条数（按错误条数近似）。"""
        return len(self.errors)

    @property
    def skipped_pushed(self) -> int:
        """因「已推送过」而被跳过的事件数。"""
        return self.duplicate_skipped

    @property
    def deferred_events(self) -> int:
        """超出单轮推送上限、留到下一轮的事件数。"""
        return self.deferred

    @property
    def actionable_count(self) -> int:
        """需要推送的事件数（不含已被去重跳过的）。"""
        return self.new_count + self.changed_count

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def notes(self) -> List[str]:
        """补充说明，供 CLI 逐条打印。"""
        out: List[str] = []
        if self.deferred_events:
            out.append(f"{self.deferred_events} 个事件超出单轮推送上限，将留到下一轮")
        if self.dry_run and self.message_count:
            out.append(f"dry-run：已渲染 {self.message_count} 条消息，未实际发送")
        return out

    def summary(self) -> str:
        parts = [f"拉取 {self.fetched} 条", f"保留 {self.filtered} 条"]
        if self.first_run:
            parts.append(f"首次基线 {self.baseline_count} 条")
        parts.extend(
            [
                f"新增 {self.new_count}",
                f"变更 {self.changed_count}",
                f"去重跳过 {self.duplicate_skipped}",
                f"消息 {self.message_count} 条",
                f"已发送 {self.sent}",
            ]
        )
        if self.dry_run:
            parts.append("dry-run 未实际发送")
        if self.errors:
            parts.append(f"错误 {len(self.errors)} 个")
        return "，".join(parts)


# --------------------------------------------------------------------------
# 过滤
# --------------------------------------------------------------------------
def _norm(value: str) -> str:
    return str(value or "").strip().lower()


def filter_items(items: Iterable[Item], config: Config) -> List[Item]:
    """按配置收敛监控范围。

    * ``ignore_statuses``：命中即丢弃（默认丢弃 closed）；
    * ``only_assigned_to``：非空时只保留指派给这些人的条目，``*`` 表示全部。
    """
    ignore = {_norm(s) for s in config.ignore_statuses if _norm(s)}
    assigned = {_norm(s) for s in config.only_assigned_to if _norm(s)}

    kept: List[Item] = []
    for item in items:
        if _norm(item.status) in ignore:
            logger.debug("忽略 %s：状态 %s 在 ignore_statuses 中", item.key, item.status)
            continue
        if assigned:
            if "*" in assigned or _norm(item.assigned_to) in assigned:
                kept.append(item)
            else:
                logger.debug("忽略 %s：指派给 %s 不在白名单", item.key, item.assigned_to)
            continue
        kept.append(item)
    return kept


# --------------------------------------------------------------------------
# 事件鉴别
# --------------------------------------------------------------------------
def make_event_key(event: Event) -> str:
    """事件幂等键：事件类型 + 条目键 + 关注字段指纹。

    同一事件（例如「Bug #12 状态变为 resolved」）只会推送一次；
    等字段再次变化时指纹变了，才会产生新的键。
    """
    return f"{event.kind}:{event.item.key}:{event.item.fingerprint[:16]}"


def detect_events(
    items: Sequence[Item],
    store: StateStore,
    *,
    first_run: bool = False,
) -> List[Event]:
    """比对状态库，产出基线 / 新增 / 变更事件（不含推送决策）。"""
    events: List[Event] = []
    for item in items:
        if first_run:
            events.append(Event(kind=EVENT_BASELINE, item=item))
            continue

        record = store.get_item(item.key)
        if record is None:
            events.append(Event(kind=EVENT_NEW, item=item))
            continue

        old_snapshot: Mapping[str, str] = record.get("snapshot") or {}
        if record.get("fingerprint") == item.fingerprint:
            continue

        changes = diff_snapshots(old_snapshot, item.snapshot())
        if not changes:
            # 指纹变化但关注字段无差异（理论上不会发生），按静默更新处理
            logger.debug("%s 指纹变化但无字段差异，按静默更新处理", item.key)
            continue
        events.append(Event(kind=EVENT_CHANGED, item=item, changes=changes))
    return events


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def run_scan(
    config: Config,
    *,
    zentao: Optional[ZentaoClient] = None,
    dingtalk: Optional[DingTalkClient] = None,
    store: Optional[StateStore] = None,
    base_dir: Optional[str | Path] = None,
    dry_run: Optional[bool] = None,
    kinds: Optional[Iterable[str]] = None,
) -> ScanResult:
    """执行一轮巡检。

    ``zentao`` / ``dingtalk`` / ``store`` 都可注入，便于离线测试；
    未提供时按配置构造真实实现。``dry_run`` 为真时只渲染不发送、不写库。
    """
    is_dry_run = config.dry_run if dry_run is None else bool(dry_run)

    owned_store = False
    if store is None:
        store = StateStore(config.state_db_path(base_dir))
        store.connect()
        owned_store = True

    try:
        client = zentao or ZentaoClient(config)
        notifier = dingtalk or DingTalkClient(config)

        result = ScanResult(dry_run=is_dry_run)

        # ---- 1. 拉取 ------------------------------------------------------
        items = client.fetch_all(list(kinds or config.monitor_kinds))
        result.fetched = len(items)

        # ---- 2. 过滤 ------------------------------------------------------
        filtered = filter_items(items, config)
        result.filtered = len(filtered)

        # ---- 3. 判定基线 / 新增 / 变更 ------------------------------------
        first_run = store.get_meta(META_BASELINE_DONE) is None
        result.first_run = first_run
        events = detect_events(filtered, store, first_run=first_run)
        result.events = events
        result.baseline_count = sum(1 for e in events if e.kind == EVENT_BASELINE)
        result.new_count = sum(1 for e in events if e.kind == EVENT_NEW)
        result.changed_count = sum(1 for e in events if e.kind == EVENT_CHANGED)
        logger.info("事件统计：%s", result.summary())

        # ---- 4. 决定哪些事件要推送 ----------------------------------------
        pending = _select_pending(events, config, first_run=first_run)

        # 去重：已经推送过的事件直接跳过
        to_send: List[Event] = []
        for event in pending:
            if not is_dry_run and store.was_pushed(make_event_key(event)):
                result.duplicate_skipped += 1
                logger.info("跳过重复事件 %s", make_event_key(event))
                continue
            to_send.append(event)

        # ---- 5. dry-run：只渲染，不发送不落库 -----------------------------
        messages = build_messages(config, to_send)
        result.message_count = len(messages)
        result.messages = list(messages)
        result.message_batch_events = sum(
            len(message.get("event_keys", [])) for message in messages
        )
        result.deferred = max(0, len(to_send) - result.message_batch_events)

        if is_dry_run:
            for message in messages:
                print("=" * 60)
                print(f"[dry-run] {message['title']}")
                print(message["text"])
            # dry-run 默认不写库：既不标记基线，也不记录推送
            return result

        # ---- 6. 推送 ------------------------------------------------------
        by_key: Dict[str, Event] = {event.item.key: event for event in to_send}
        successfully_pushed: List[Event] = []

        for message in messages:
            batch = [
                by_key[key]
                for key in message.get("event_keys", [])
                if key in by_key
            ]
            if not batch:
                continue
            try:
                notifier.send_markdown(message["title"], message["text"])
            except DingTalkError as exc:
                # 失败即停止本轮剩余消息：多半是限流 / 配置问题，继续发只会更糟
                result.errors.append(str(exc))
                logger.error("推送失败，本轮剩余消息已放弃：%s", exc)
                break
            result.sent += 1
            successfully_pushed.extend(batch)
            logger.info("推送成功：%s（%d 条事件）", message["title"], len(batch))

        # ---- 7. 只在推送成功后落库 ----------------------------------------
        _persist_success(store, result, successfully_pushed)

        # 首次基线：即使基线事件不推送，也必须把快照写进库并标记基线完成，
        # 否则下一轮仍会被判定为「首次运行」而反复告警。
        if first_run:
            baseline_events = [e for e in events if e.kind == EVENT_BASELINE]
            baseline_pushed_keys = {make_event_key(e) for e in successfully_pushed}
            pending_baseline = [
                e for e in baseline_events if make_event_key(e) not in baseline_pushed_keys
            ]
            if pending_baseline and result.errors:
                # 基线推送失败时不要标记基线完成，避免丢掉这批告警
                logger.warning("基线事件推送失败，暂不标记基线完成，下轮重试")
                result.deferred += len(pending_baseline)
            else:
                for event in pending_baseline:
                    try:
                        store.save_item(event.item)
                    except Exception as exc:  # noqa: BLE001
                        logger.error("保存基线 %s 失败：%s", event.item.key, exc)
                        result.errors.append(f"保存基线 {event.item.key} 失败：{exc}")
                if not result.errors:
                    store.set_meta(META_BASELINE_DONE, "1")
                    logger.info("已完成首次基线，写入 %d 条快照", len(pending_baseline))

        if successfully_pushed:
            store.set_meta(META_LAST_RUN, str(len(successfully_pushed)))

        return result
    finally:
        if owned_store and store is not None:
            store.close()


def _select_pending(
    events: Sequence[Event],
    config: Config,
    *,
    first_run: bool,
) -> List[Event]:
    """从全部事件中挑出需要推送的部分。

    基线事件默认只入库不推送（避免第一次接入时刷屏），
    除非显式打开 ``notify_on_baseline``。
    """
    pending: List[Event] = []
    for event in events:
        if event.kind == EVENT_BASELINE:
            if first_run and config.notify_on_baseline:
                pending.append(event)
            continue
        pending.append(event)
    return pending


def _persist_success(
    store: StateStore,
    result: ScanResult,
    events: Sequence[Event],
) -> None:
    """把推送成功的事件写库：推送流水 + 最新快照。"""
    if not events:
        return

    rows: List[Dict[str, str]] = []
    for event in events:
        event_key = make_event_key(event)
        rows.append(
            {
                "event_key": event_key,
                "kind": event.kind,
                "message": render_event(event)[:500],
            }
        )
        result.pushed_keys.append(event_key)

    try:
        store.record_pushes(rows)
    except Exception as exc:  # noqa: BLE001 - 落库失败不应掩盖推送结果
        logger.error("记录推送流水失败：%s", exc)
        result.errors.append(f"记录推送流水失败：{exc}")

    for event in events:
        try:
            store.save_item(event.item)
        except Exception as exc:  # noqa: BLE001
            logger.error("保存 %s 快照失败：%s", event.item.key, exc)
            result.errors.append(f"保存 {event.item.key} 快照失败：{exc}")


# --------------------------------------------------------------------------
# 自检辅助
# --------------------------------------------------------------------------
def build_test_event(config: Config) -> Event:
    """构造一条假事件，用于验证钉钉链路是否通。"""
    item = Item(
        kind="bug",
        item_id="0",
        title="ztnotify 连通性测试",
        status="active",
        assigned_to="demo",
        pri="3",
        url="",
    )
    return Event(kind=EVENT_NEW, item=item)


def describe_store(store: StateStore) -> Dict[str, Any]:
    """汇总状态库概况，供 ``dump`` 子命令打印。"""
    return {
        "items": store.count_items(),
        "pushes": store.count_pushes(),
        "baseline_done": store.get_meta(META_BASELINE_DONE),
        "last_run": store.get_meta(META_LAST_RUN),
    }


# --------------------------------------------------------------------------
# 面向 CLI 的封装
# --------------------------------------------------------------------------
@dataclass
class BaselineStats:
    """``init`` 子命令的统计结果。"""

    scanned: int = 0
    recorded: int = 0
    skipped: int = 0


class Scanner:
    """把 ``run_scan`` 包装成有状态对象，供 CLI 复用同一个状态库连接。"""

    def __init__(
        self,
        config: Config,
        *,
        store: StateStore,
        zentao: Optional[ZentaoClient] = None,
        dingtalk: Optional[DingTalkClient] = None,
        base_dir: Optional[str | Path] = None,
    ) -> None:
        self.config = config
        self.store = store
        self.zentao = zentao
        self.dingtalk = dingtalk
        self.base_dir = base_dir

    def scan_once(self, *, dry_run: Optional[bool] = None) -> ScanResult:
        """执行一轮巡检（拉取 → 比对 → 推送 → 入库）。"""
        return run_scan(
            self.config,
            zentao=self.zentao,
            dingtalk=self.dingtalk,
            store=self.store,
            base_dir=self.base_dir,
            dry_run=dry_run,
        )

    def build_baseline(self, *, dry_run: bool = False) -> BaselineStats:
        """建立基线：把当前条目全部记为已知，不推送。"""
        client = self.zentao or ZentaoClient(self.config)
        items = client.fetch_all(list(self.config.monitor_kinds))
        kept = filter_items(items, self.config)

        stats = BaselineStats(scanned=len(items))
        for item in kept:
            if self.store.get_item(item.key) is not None:
                stats.skipped += 1
                continue
            if not dry_run:
                self.store.save_item(item)
            stats.recorded += 1

        if not dry_run:
            self.store.set_meta(META_BASELINE_DONE, "1")
        return stats

"""端到端离线测试：拉取 → 比对 → 去重 → 推送 → 入库。

全部通过注入假 transport / 假客户端完成，不发起任何真实网络请求：

    FakeZentao   按页返回构造好的禅道 JSON
    FakeDingTalk 记录被推送的消息，可设置成失败

重点验证的语义（与 scanner.py 的幂等设计对应）：

    1. 首次运行只建基线、不推送历史条目；
    2. 基线之后再出现新条目 → 产生「新增」并推送；
    3. 关注字段变化 → 产生「变更」并推送，且变更明细正确；
    4. 同一轮或下一轮重复扫描 → 幂等去重，不会重复推送；
    5. dry-run 只渲染、不发送、不写库，可反复执行；
    6. 推送失败时不落库，下一轮能重试且不丢告警。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from ztnotify.config import Config
from ztnotify.dingtalk import DingTalkClient, DingTalkError
from ztnotify.formatter import build_messages
from ztnotify.models import EVENT_CHANGED, EVENT_NEW, Event, Item
from ztnotify.scanner import (
    META_BASELINE_DONE,
    ScanResult,
    Scanner,
    detect_events,
    filter_items,
    make_event_key,
    run_scan,
)
from ztnotify.store import StateStore
from ztnotify.transport import HttpResponse
from ztnotify.zentao_client import ZentaoClient


# ---------------------------------------------------------------------------
# 假实现
# ---------------------------------------------------------------------------
class FakeZentao:
    """假禅道客户端：只实现 scanner 用到的 ``fetch_all``。"""

    def __init__(self, items: Sequence[Item]) -> None:
        self.items = list(items)
        self.calls = 0

    def fetch_all(self, kinds: Optional[Sequence[str]] = None) -> List[Item]:
        self.calls += 1
        if kinds is None:
            return list(self.items)
        wanted = {str(k).lower() for k in kinds}
        return [item for item in self.items if item.kind in wanted]

    def fetch_kind(self, kind: str, product_ids: Any = None) -> List[Item]:
        return [item for item in self.items if item.kind == kind]

    def ensure_login(self) -> str:
        return "fake-token"


class FakeDingTalk:
    """假钉钉客户端：记录消息，可配置成连续失败。"""

    def __init__(self, fail_times: int = 0) -> None:
        self.sent: List[Dict[str, Any]] = []
        self.fail_times = fail_times
        self.attempts = 0

    def send_markdown(
        self,
        title: str,
        text: str,
        *,
        at_mobiles: Optional[Sequence[str]] = None,
        at_all: Optional[bool] = None,
        inject_mentions: bool = True,
    ) -> Dict[str, Any]:
        self.attempts += 1
        if self.attempts <= self.fail_times:
            raise DingTalkError("模拟钉钉限流", code=130101)
        self.sent.append({"title": title, "text": text})
        return {"errcode": 0, "errmsg": "ok"}


# ---------------------------------------------------------------------------
# 构造辅助
# ---------------------------------------------------------------------------
def make_item(
    item_id: str = "1",
    kind: str = "bug",
    title: str = "登录页白屏",
    status: str = "active",
    assigned_to: str = "zhangsan",
    **kwargs: Any,
) -> Item:
    return Item(
        kind=kind,
        item_id=item_id,
        title=title,
        status=status,
        assigned_to=assigned_to,
        url=f"http://zt.example.com/{kind}-view-{item_id}.html",
        **kwargs,
    )


def make_config(tmpdir: str, **overrides: Any) -> Config:
    """构造一份可直接使用的配置（带临时状态库）。"""
    values: Dict[str, Any] = {
        "zentao_base_url": "http://zt.example.com",
        "zentao_account": "bot",
        "zentao_password": "secret",
        "dingtalk_webhook": "https://oapi.dingtalk.com/robot/send?access_token=abc123",
        "state_db": str(Path(tmpdir) / "state.db"),
        "monitor_kinds": ["bug", "task"],
        "poll_interval": 60,
    }
    values.update(overrides)
    config = Config(**values)
    return config


class PipelineTestBase(unittest.TestCase):
    """每个用例一套独立的临时目录与状态库。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmpdir = self._tmp.name
        self.config = make_config(self.tmpdir)
        self.store = StateStore(self.config.state_db)
        self.store.connect()
        self.addCleanup(self.store.close)

    def scan(
        self,
        items: Sequence[Item],
        *,
        dry_run: bool = False,
        dingtalk: Optional[FakeDingTalk] = None,
    ) -> ScanResult:
        """用假客户端跑一轮扫描。"""
        return run_scan(
            self.config,
            zentao=FakeZentao(items),
            dingtalk=dingtalk or FakeDingTalk(),
            store=self.store,
            dry_run=dry_run,
        )


# ---------------------------------------------------------------------------
# 基线
# ---------------------------------------------------------------------------
class BaselineTests(PipelineTestBase):
    def test_first_run_builds_baseline_without_pushing(self) -> None:
        """首次运行：历史条目只入库，不推送。"""
        notifier = FakeDingTalk()
        items = [make_item("1"), make_item("2", kind="task")]

        result = self.scan(items, dingtalk=notifier)

        self.assertTrue(result.first_run)
        self.assertEqual(result.baseline_count, 2)
        self.assertEqual(result.new_count, 0)
        self.assertEqual(result.sent, 0)
        self.assertEqual(notifier.sent, [])
        # 基线必须落库，否则下一轮又会当首次运行
        self.assertEqual(self.store.count_items(), 2)
        self.assertEqual(self.store.get_meta(META_BASELINE_DONE), "1")

    def test_baseline_can_be_pushed_when_enabled(self) -> None:
        """打开 notify_on_baseline 后，基线条目也推送。"""
        self.config.notify_on_baseline = True
        notifier = FakeDingTalk()

        result = self.scan([make_item("1")], dingtalk=notifier)

        self.assertTrue(result.first_run)
        self.assertEqual(result.sent, 1)
        self.assertEqual(len(notifier.sent), 1)
        self.assertIn("登录页白屏", notifier.sent[0]["text"])

    def test_baseline_does_not_notify_history_on_second_run(self) -> None:
        """基线之后再扫描同样的数据，不应产生任何事件。"""
        items = [make_item("1"), make_item("2")]
        self.scan(items)

        notifier = FakeDingTalk()
        result = self.scan(items, dingtalk=notifier)

        self.assertFalse(result.first_run)
        self.assertEqual(result.new_count, 0)
        self.assertEqual(result.changed_count, 0)
        self.assertEqual(notifier.sent, [])

    def test_build_baseline_records_items(self) -> None:
        """init 子命令走的 build_baseline 应把条目写入状态库并标记基线。"""
        scanner = Scanner(self.config, store=self.store, zentao=FakeZentao([make_item("7")]))

        stats = scanner.build_baseline()

        self.assertEqual(stats.scanned, 1)
        self.assertEqual(stats.recorded, 1)
        self.assertEqual(stats.skipped, 0)
        self.assertEqual(self.store.count_items(), 1)
        self.assertEqual(self.store.get_meta(META_BASELINE_DONE), "1")

    def test_build_baseline_is_idempotent(self) -> None:
        """重复建基线时已有的条目计入 skipped。"""
        scanner = Scanner(self.config, store=self.store, zentao=FakeZentao([make_item("7")]))
        scanner.build_baseline()

        stats = scanner.build_baseline()

        self.assertEqual(stats.scanned, 1)
        self.assertEqual(stats.recorded, 0)
        self.assertEqual(stats.skipped, 1)


# ---------------------------------------------------------------------------
# 新增
# ---------------------------------------------------------------------------
class NewItemTests(PipelineTestBase):
    def test_new_item_after_baseline_is_notified(self) -> None:
        self.scan([make_item("1")])

        notifier = FakeDingTalk()
        result = self.scan([make_item("1"), make_item("2", title="导出功能报错")], dingtalk=notifier)

        self.assertEqual(result.new_count, 1)
        self.assertEqual(result.sent, 1)
        self.assertEqual(len(notifier.sent), 1)
        self.assertIn("导出功能报错", notifier.sent[0]["text"])
        # 新条目已入库
        self.assertEqual(self.store.count_items(), 2)

    def test_closed_items_are_filtered_out(self) -> None:
        """ignore_statuses 命中的条目不产生事件。"""
        self.scan([make_item("1")])

        notifier = FakeDingTalk()
        result = self.scan(
            [make_item("1"), make_item("2", status="closed")],
            dingtalk=notifier,
        )

        self.assertEqual(result.fetched, 2)
        self.assertEqual(result.filtered, 1)
        self.assertEqual(result.new_count, 0)
        self.assertEqual(notifier.sent, [])


# ---------------------------------------------------------------------------
# 变更
# ---------------------------------------------------------------------------
class ChangedItemTests(PipelineTestBase):
    def test_status_change_produces_changed_event(self) -> None:
        self.scan([make_item("1", status="active")])

        notifier = FakeDingTalk()
        result = self.scan([make_item("1", status="resolved")], dingtalk=notifier)

        self.assertEqual(result.new_count, 0)
        self.assertEqual(result.changed_count, 1)
        self.assertEqual(result.sent, 1)
        text = notifier.sent[0]["text"]
        self.assertIn("状态", text)
        self.assertIn("active", text)
        self.assertIn("resolved", text)

    def test_assignee_change_produces_changed_event(self) -> None:
        self.scan([make_item("1", assigned_to="zhangsan")])

        notifier = FakeDingTalk()
        result = self.scan([make_item("1", assigned_to="lisi")], dingtalk=notifier)

        self.assertEqual(result.changed_count, 1)
        self.assertIn("指派给", notifier.sent[0]["text"])
        self.assertIn("lisi", notifier.sent[0]["text"])

    def test_multiple_fields_change_in_one_event(self) -> None:
        self.scan([make_item("1", status="active", assigned_to="zhangsan", pri="3")])

        result = self.scan(
            [make_item("1", status="resolved", assigned_to="lisi", pri="1")]
        )

        self.assertEqual(result.changed_count, 1)
        event = result.events[0]
        self.assertEqual(event.kind, EVENT_CHANGED)
        changed_fields = {change.field for change in event.changes}
        self.assertEqual(changed_fields, {"status", "assigned_to", "pri"})

    def test_unwatched_field_change_is_silent(self) -> None:
        """只改未关注字段（如 project）不应产生变更事件。"""
        self.scan([make_item("1", project="A 项目")])

        notifier = FakeDingTalk()
        result = self.scan([make_item("1", project="B 项目")], dingtalk=notifier)

        self.assertEqual(result.changed_count, 0)
        self.assertEqual(notifier.sent, [])


# ---------------------------------------------------------------------------
# 去重
# ---------------------------------------------------------------------------
class DedupeTests(PipelineTestBase):
    def test_same_change_is_not_pushed_twice(self) -> None:
        """同一变更在下一轮仍存在时，应被幂等去重。"""
        self.scan([make_item("1", status="active")])

        notifier = FakeDingTalk()
        self.scan([make_item("1", status="resolved")], dingtalk=notifier)
        self.assertEqual(len(notifier.sent), 1)

        # 第二轮：数据没再变，不应重复推送
        result = self.scan([make_item("1", status="resolved")], dingtalk=notifier)

        self.assertEqual(result.changed_count, 0)
        self.assertEqual(result.duplicate_skipped, 0)
        self.assertEqual(len(notifier.sent), 1)

    def test_push_history_prevents_resend_after_store_reset_snapshot(self) -> None:
        """即使快照没更新（推送成功后未落库的场景），推送流水也能挡住重复。"""
        self.scan([make_item("1", status="active")])

        # 手动制造「推送记录已写、快照未更新」的状态
        event = Event(kind=EVENT_CHANGED, item=make_item("1", status="resolved"))
        self.store.record_push(make_event_key(event), kind="changed", message="历史推送")

        notifier = FakeDingTalk()
        result = self.scan([make_item("1", status="resolved")], dingtalk=notifier)

        self.assertEqual(result.duplicate_skipped, 1)
        self.assertEqual(notifier.sent, [])

    def test_event_key_differs_when_fields_change_again(self) -> None:
        """字段再次变化时事件键不同，因此仍会推送。"""
        self.scan([make_item("1", status="active")])

        first = Event(kind=EVENT_CHANGED, item=make_item("1", status="resolved"))
        second = Event(kind=EVENT_CHANGED, item=make_item("1", status="closed"))
        self.assertNotEqual(make_event_key(first), make_event_key(second))

    def test_pushed_keys_recorded_in_store(self) -> None:
        self.scan([make_item("1")])

        result = self.scan([make_item("2", title="新问题")])

        self.assertEqual(result.sent, 1)
        self.assertEqual(self.store.count_pushes(), 1)
        self.assertEqual(len(result.pushed_keys), 1)


# ---------------------------------------------------------------------------
# dry-run
# ---------------------------------------------------------------------------
class DryRunTests(PipelineTestBase):
    def test_dry_run_does_not_send_or_persist(self) -> None:
        self.scan([make_item("1")])

        notifier = FakeDingTalk()
        result = self.scan([make_item("1"), make_item("2")], dry_run=True, dingtalk=notifier)

        self.assertTrue(result.dry_run)
        self.assertEqual(result.message_count, 1)
        self.assertEqual(notifier.sent, [])
        self.assertEqual(result.sent, 0)
        # 未写库：仍然只有基线那 1 条
        self.assertEqual(self.store.count_items(), 1)
        self.assertEqual(self.store.count_pushes(), 0)

    def test_dry_run_is_repeatable(self) -> None:
        """dry-run 不写库，所以反复执行都应看到同一条待推送事件。"""
        self.scan([make_item("1")])

        first = self.scan([make_item("2")], dry_run=True)
        second = self.scan([make_item("2")], dry_run=True)

        self.assertEqual(first.message_count, 1)
        self.assertEqual(second.message_count, 1)
        self.assertEqual(first.new_count, second.new_count)

    def test_dry_run_on_empty_store_reports_baseline(self) -> None:
        result = self.scan([make_item("1"), make_item("2")], dry_run=True)

        self.assertTrue(result.first_run)
        self.assertEqual(result.baseline_count, 2)
        self.assertEqual(result.sent, 0)
        self.assertEqual(self.store.count_items(), 0)


# ---------------------------------------------------------------------------
# 失败与重试
# ---------------------------------------------------------------------------
class FailureTests(PipelineTestBase):
    def test_push_failure_does_not_persist(self) -> None:
        """推送失败时不应写入快照，保证下一轮能重试。"""
        self.scan([make_item("1")])

        failing = FakeDingTalk(fail_times=99)
        result = self.scan([make_item("2", title="新问题")], dingtalk=failing)

        self.assertEqual(result.sent, 0)
        self.assertGreaterEqual(len(result.errors), 1)
        self.assertFalse(result.ok)
        # 未落库，下一轮还能检测到这条新增
        self.assertEqual(self.store.count_items(), 1)
        self.assertEqual(self.store.count_pushes(), 0)

    def test_failed_push_is_retried_next_round(self) -> None:
        self.scan([make_item("1")])

        self.scan([make_item("2", title="新问题")], dingtalk=FakeDingTalk(fail_times=99))

        # 下一轮恢复正常，应该补发这条新增
        notifier = FakeDingTalk()
        result = self.scan([make_item("2", title="新问题")], dingtalk=notifier)

        self.assertEqual(result.new_count, 1)
        self.assertEqual(result.sent, 1)
        self.assertEqual(len(notifier.sent), 1)

    def test_baseline_meta_not_set_when_baseline_push_fails(self) -> None:
        """基线推送失败时不应标记基线完成，避免丢掉这批告警。"""
        self.config.notify_on_baseline = True

        result = self.scan([make_item("1")], dingtalk=FakeDingTalk(fail_times=99))

        self.assertTrue(result.first_run)
        self.assertNotEqual(self.store.get_meta(META_BASELINE_DONE), "1")


# ---------------------------------------------------------------------------
# 消息分批
# ---------------------------------------------------------------------------
class BatchingTests(PipelineTestBase):
    def test_items_are_split_by_max_items(self) -> None:
        self.config.max_items_per_message = 2
        self.config.max_messages_per_run = 10

        events = [Event(kind=EVENT_NEW, item=make_item(str(i))) for i in range(5)]
        messages = build_messages(self.config, events)

        self.assertEqual(len(messages), 3)  # 2 + 2 + 1
        self.assertEqual(len(messages[0]["event_keys"]), 2)
        self.assertEqual(len(messages[2]["event_keys"]), 1)

    def test_messages_are_capped_by_max_messages_per_run(self) -> None:
        self.config.max_items_per_message = 1
        self.config.max_messages_per_run = 2

        events = [Event(kind=EVENT_NEW, item=make_item(str(i))) for i in range(5)]
        messages = build_messages(self.config, events)

        self.assertEqual(len(messages), 2)

    def test_deferred_events_reported(self) -> None:
        self.config.max_items_per_message = 1
        self.config.max_messages_per_run = 1
        self.scan([make_item("1")])

        items = [make_item(str(i)) for i in range(2, 6)]
        result = self.scan(items)

        self.assertEqual(result.sent, 1)
        self.assertGreater(result.deferred_events, 0)
        # 只发了 1 条消息、落了 1 个事件
        self.assertEqual(len(result.pushed_keys), 1)

    def test_all_messages_share_title_prefix(self) -> None:
        self.config.title_prefix = "自定义前缀"
        self.scan([make_item("1")])

        self.config.max_items_per_message = 1
        notifier = FakeDingTalk()
        self.scan([make_item("2"), make_item("3")], dingtalk=notifier)

        self.assertTrue(notifier.sent)
        for message in notifier.sent:
            self.assertTrue(message["title"].startswith("自定义前缀"))


# ---------------------------------------------------------------------------
# 端到端：真实 ZentaoClient + 假 transport
# ---------------------------------------------------------------------------
class EndToEndTransportTests(unittest.TestCase):
    """用假 transport 驱动真实的 ZentaoClient 与 DingTalkClient。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmpdir = self._tmp.name
        self.config = make_config(self.tmpdir)
        # 用账号密码登录，让客户端先走 /tokens
        self.config.zentao_token = ""

    def test_full_pipeline_over_fake_http(self) -> None:
        bugs: List[Mapping[str, Any]] = [
            {
                "id": 101,
                "title": "首页加载慢",
                "status": "active",
                "assignedTo": "zhangsan",
                "pri": "2",
            }
        ]
        requests: List[Dict[str, Any]] = []

        def transport(
            method: str,
            url: str,
            *,
            headers: Optional[Mapping[str, str]] = None,
            body: Optional[Any] = None,
            timeout: float = 20.0,
            verify_ssl: bool = True,
        ) -> HttpResponse:
            import json

            requests.append({"method": method, "url": url})
            if url.endswith("/tokens"):
                return HttpResponse(200, json.dumps({"token": "tok-1"}).encode())
            if "/bugs" in url:
                return HttpResponse(200, json.dumps({"bugs": bugs}).encode())
            if "oapi.dingtalk.com" in url:
                return HttpResponse(200, json.dumps({"errcode": 0, "errmsg": "ok"}).encode())
            return HttpResponse(200, json.dumps({"data": []}).encode())

        zentao = ZentaoClient(self.config, transport=transport)
        dingtalk = DingTalkClient(self.config, transport=transport, sleep=lambda _: None)

        store = StateStore(self.config.state_db)
        store.connect()
        self.addCleanup(store.close)

        # 第一轮：建基线
        first = run_scan(
            self.config, zentao=zentao, dingtalk=dingtalk, store=store
        )
        self.assertTrue(first.first_run)
        self.assertEqual(first.baseline_count, 1)
        self.assertEqual(first.sent, 0)

        # 数据变化 + 新增一条
        bugs.append(
            {
                "id": 102,
                "title": "导出失败",
                "status": "active",
                "assignedTo": "lisi",
                "pri": "1",
            }
        )
        bugs[0] = dict(bugs[0], status="resolved")

        second = run_scan(
            self.config, zentao=zentao, dingtalk=dingtalk, store=store
        )

        self.assertFalse(second.first_run)
        self.assertEqual(second.new_count, 1)
        self.assertEqual(second.changed_count, 1)
        self.assertEqual(second.sent, 1)

        # 第三轮：无变化 → 不推送
        third = run_scan(
            self.config, zentao=zentao, dingtalk=dingtalk, store=store
        )
        self.assertEqual(third.new_count, 0)
        self.assertEqual(third.changed_count, 0)
        self.assertEqual(third.sent, 0)

        # 状态库里应该有 2 条记录
        self.assertEqual(store.count_items(), 2)


if __name__ == "__main__":
    unittest.main()

"""基础组件的离线单测：配置、模型、加签、格式化、状态库。

全部不联网：钉钉与禅道都用假 transport 或纯函数验证。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import tempfile
import unittest
from pathlib import Path

from ztnotify import __version__
from ztnotify.config import (
    Config,
    EnvSource,
    mask_secret,
    parse_bool,
    parse_env_file,
    parse_list,
)
from ztnotify.dingtalk import (
    ERR_OK,
    DingTalkClient,
    DingTalkError,
    build_payload,
    sign,
    signed_url,
)
from ztnotify.formatter import build_messages, chunk_events, compose_title, render_event
from ztnotify.models import (
    EVENT_BASELINE,
    EVENT_CHANGED,
    EVENT_NEW,
    Change,
    Event,
    Item,
    WATCHED_FIELDS,
    diff_snapshots,
    item_from_payload,
)
from ztnotify.store import StateStore, StoreError
from ztnotify.transport import HttpResponse, Transport, encode_json, join_url, with_query


def make_item(
    item_id: str = "1",
    *,
    kind: str = "bug",
    title: str = "示例标题",
    status: str = "active",
    assigned_to: str = "alice",
    pri: str = "3",
) -> Item:
    return Item(
        kind=kind,
        item_id=item_id,
        title=title,
        status=status,
        assigned_to=assigned_to,
        pri=pri,
        url=f"http://zentao.example.com/{kind}-view-{item_id}.html",
    )


def temp_store(testcase: unittest.TestCase) -> StateStore:
    """创建临时状态库并在测试结束时清理。"""
    tmpdir = tempfile.mkdtemp(prefix="ztnotify-test-")
    path = Path(tmpdir) / "state.db"
    store = StateStore(path)
    store.connect()

    def cleanup() -> None:
        store.close()
        for child in Path(tmpdir).iterdir():
            try:
                child.unlink()
            except OSError:
                pass
        try:
            Path(tmpdir).rmdir()
        except OSError:
            pass

    testcase.addCleanup(cleanup)
    return store


# --------------------------------------------------------------------------
# transport
# --------------------------------------------------------------------------
class TransportTests(unittest.TestCase):
    def test_protocol_importable(self) -> None:
        """Protocol 已正确导入（修复前 import transport 会 NameError）。"""
        self.assertTrue(hasattr(Transport, "__call__") or callable(Transport))

    def test_http_response_json(self) -> None:
        response = HttpResponse(200, encode_json({"errcode": 0}))
        self.assertEqual(response.json(), {"errcode": 0})

    def test_http_response_bad_json(self) -> None:
        with self.assertRaises(ValueError):
            HttpResponse(200, b"not-json").json()

    def test_join_url(self) -> None:
        self.assertEqual(join_url("http://a/", "/x"), "http://a/x")
        self.assertEqual(join_url("http://a", "http://b/c"), "http://b/c")

    def test_with_query(self) -> None:
        self.assertEqual(with_query("http://a/x", {"p": 1, "n": None}), "http://a/x?p=1")
        self.assertEqual(with_query("http://a/x?k=1", {"p": 2}), "http://a/x?k=1&p=2")


# --------------------------------------------------------------------------
# config
# --------------------------------------------------------------------------
class ConfigParseTests(unittest.TestCase):
    def test_parse_bool(self) -> None:
        self.assertTrue(parse_bool("yes"))
        self.assertTrue(parse_bool("是"))
        self.assertFalse(parse_bool("0"))
        self.assertTrue(parse_bool(None, default=True))

    def test_parse_list(self) -> None:
        self.assertEqual(parse_list("a,b;c d"), ["a", "b", "c", "d"])
        self.assertEqual(parse_list(["x", " y "]), ["x", "y"])
        self.assertEqual(parse_list("", ["d"]), ["d"])

    def test_mask_secret(self) -> None:
        self.assertEqual(mask_secret(""), "(未配置)")
        self.assertNotIn("secret", mask_secret("supersecretvalue"))

    def test_parse_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "# 注释\n"
                "export ZT_BASE_URL=http://zentao.example.com\n"
                'DINGTALK_SECRET="abc"\n'
                "BAD_LINE\n",
                encoding="utf-8",
            )
            data = parse_env_file(path)
            self.assertEqual(data["ZT_BASE_URL"], "http://zentao.example.com")
            self.assertEqual(data["DINGTALK_SECRET"], "abc")

    def test_env_precedence(self) -> None:
        """命令行 > 环境变量 > .env > 默认值。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("ZT_BASE_URL=http://from-env-file\nZT_POLL_INTERVAL=99\n", encoding="utf-8")

            source = EnvSource.load(
                env_file=path,
                environ={"ZT_BASE_URL": "http://from-environ"},
                overrides={"ZT_BASE_URL": "http://from-cli"},
            )
            config = Config.from_source(source)
            self.assertEqual(config.zentao_base_url, "http://from-cli")
            self.assertEqual(config.poll_interval, 99)

    def test_new_config_fields(self) -> None:
        """title_prefix / notify_on_baseline / dingtalk_retries 可解析。"""
        config = Config.from_source(
            EnvSource(
                {
                    "ZT_TITLE_PREFIX": "告警中心",
                    "ZT_NOTIFY_ON_BASELINE": "1",
                    "DINGTALK_RETRIES": "5",
                }
            )
        )
        self.assertEqual(config.title_prefix, "告警中心")
        self.assertTrue(config.notify_on_baseline)
        self.assertEqual(config.dingtalk_retries, 5)

    def test_new_config_defaults(self) -> None:
        config = Config.from_source(EnvSource({}))
        self.assertEqual(config.title_prefix, "禅道提醒")
        self.assertFalse(config.notify_on_baseline)
        self.assertEqual(config.dingtalk_retries, 2)

    def test_monitor_kinds_normalized(self) -> None:
        config = Config.from_source(EnvSource({"ZT_MONITOR_KINDS": "bug,task,unknown,bug"}))
        self.assertEqual(config.monitor_kinds, ["bug", "task"])

    def test_validate_missing_credentials(self) -> None:
        config = Config.from_source(EnvSource({"ZT_BASE_URL": "http://z.example.com"}))
        problems = config.validate(require_dingtalk=False)
        self.assertTrue(any("ZT_ACCOUNT" in p or "ZT_TOKEN" in p for p in problems))

    def test_validate_dry_run_allows_no_webhook(self) -> None:
        config = Config.from_source(
            EnvSource({"ZT_BASE_URL": "http://z.example.com", "ZT_TOKEN": "t", "ZT_DRY_RUN": "1"})
        )
        self.assertEqual(config.validate(require_dingtalk=True), [])

    def test_describe_hides_secrets(self) -> None:
        config = Config.from_source(
            EnvSource({"ZT_PASSWORD": "p@ssw0rd-very-secret", "DINGTALK_SECRET": "sec-1234567890"})
        )
        text = config.describe()
        self.assertNotIn("p@ssw0rd-very-secret", text)
        self.assertNotIn("sec-1234567890", text)

    def test_state_db_path(self) -> None:
        config = Config.from_source(EnvSource({"ZT_STATE_DB": "state/x.db"}))
        resolved = config.state_db_path("/base")
        self.assertEqual(resolved, Path("/base") / "state" / "x.db")


# --------------------------------------------------------------------------
# models
# --------------------------------------------------------------------------
class ModelTests(unittest.TestCase):
    def test_item_key_and_label(self) -> None:
        item = make_item("7")
        self.assertEqual(item.key, "bug:7")
        self.assertEqual(item.display_id, "Bug #7")

    def test_fingerprint_stable_and_change_sensitive(self) -> None:
        item = make_item("1")
        self.assertEqual(item.fingerprint, make_item("1").fingerprint)
        changed = make_item("1", status="resolved")
        self.assertNotEqual(item.fingerprint, changed.fingerprint)

    def test_unwatched_field_does_not_change_fingerprint(self) -> None:
        """非关注字段（如标题之外的内部字段）不应引起指纹抖动。"""
        a = make_item("1")
        b = make_item("1")
        b.extra = {"noise": "x"}
        self.assertEqual(a.fingerprint, b.fingerprint)

    def test_diff_snapshots(self) -> None:
        old = make_item("1").snapshot()
        new = make_item("1", status="resolved", assigned_to="bob").snapshot()
        changes = diff_snapshots(old, new)
        fields = {c.field for c in changes}
        self.assertEqual(fields, {"status", "assigned_to"})
        rendered = changes[0].render()
        self.assertIn("→", rendered)

    def test_diff_detects_no_change(self) -> None:
        item = make_item("1")
        self.assertEqual(diff_snapshots(item.snapshot(), item.snapshot()), [])

    def test_item_from_payload(self) -> None:
        payload = {
            "id": 42,
            "title": "登录失败",
            "status": "active",
            "assignedTo": {"id": 1, "realname": "张三"},
            "openedBy": {"id": 2, "realname": "李四"},
            "pri": 2,
            "severity": 3,
        }
        item = item_from_payload("bug", payload, "http://z.example.com")
        self.assertIsNotNone(item)
        assert item is not None
        self.assertEqual(item.item_id, "42")
        self.assertEqual(item.assigned_to, "张三")
        self.assertEqual(item.opened_by, "李四")
        self.assertEqual(item.pri, "2")
        self.assertEqual(item.url, "http://z.example.com/bug-view-42.html")

    def test_item_from_payload_rejects_missing_id(self) -> None:
        self.assertIsNone(item_from_payload("bug", {"title": "x"}))

    def test_event_labels(self) -> None:
        event = Event(kind=EVENT_NEW, item=make_item())
        self.assertEqual(event.event_label, "新增")
        self.assertTrue(event.is_actionable)
        self.assertFalse(Event(kind=EVENT_BASELINE, item=make_item()).is_actionable)


# --------------------------------------------------------------------------
# dingtalk
# --------------------------------------------------------------------------
class DingTalkSignTests(unittest.TestCase):
    def test_sign_matches_reference(self) -> None:
        """按官方算法独立复算一遍，确认加签实现正确。"""
        secret = "SEC0000"
        timestamp = 1700000000000
        string_to_sign = f"{timestamp}\n{secret}"
        expected = urllib_quote(
            base64.b64encode(
                hmac.new(
                    secret.encode("utf-8"),
                    string_to_sign.encode("utf-8"),
                    digestmod=hashlib.sha256,
                ).digest()
            ).decode("utf-8")
        )
        self.assertEqual(sign(secret, timestamp), expected)

    def test_sign_empty_secret(self) -> None:
        self.assertEqual(sign("", 123), "")

    def test_signed_url_without_secret(self) -> None:
        url = "https://oapi.dingtalk.com/robot/send?access_token=abc"
        self.assertEqual(signed_url(url, "", 1), url)

    def test_signed_url_appends_params_once(self) -> None:
        url = "https://oapi.dingtalk.com/robot/send?access_token=abc"
        result = signed_url(url, "sec", 1700000000000)
        self.assertIn("timestamp=1700000000000", result)
        self.assertIn("sign=", result)
        self.assertEqual(result.count("access_token="), 1)
        self.assertEqual(result.count("sign="), 1)

    def test_sign_is_not_double_encoded(self) -> None:
        """sign 已是编码值，若被二次编码会出现 %25。"""
        url = signed_url("https://x/robot?access_token=a", "secret", 1700000000000)
        self.assertNotIn("%25", url)

    def test_build_payload(self) -> None:
        payload = build_payload("标题", "正文", ["13800000000"], False)
        self.assertEqual(payload["msgtype"], "markdown")
        self.assertEqual(payload["markdown"]["title"], "标题")
        self.assertEqual(payload["at"]["atMobiles"], ["13800000000"])
        self.assertFalse(payload["at"]["isAtAll"])


def urllib_quote(text: str) -> str:
    import urllib.parse

    return urllib.parse.quote_plus(text)


class FakeDingTalkTransport:
    """记录请求并按脚本返回响应。"""

    def __init__(self, responses=None) -> None:
        self.calls = []
        self.responses = list(responses or [HttpResponse(200, b'{"errcode":0,"errmsg":"ok"}')])

    def __call__(self, method, url, *, headers=None, body=None, timeout=10.0, verify_ssl=True):
        self.calls.append({"method": method, "url": url, "body": body})
        if not self.responses:
            return HttpResponse(200, b'{"errcode":0,"errmsg":"ok"}')
        return self.responses.pop(0)


class DingTalkClientTests(unittest.TestCase):
    def make_config(self, **kwargs) -> Config:
        config = Config()
        config.dingtalk_webhook = "https://oapi.dingtalk.com/robot/send?access_token=tok"
        config.dingtalk_secret = kwargs.pop("secret", "")
        config.dingtalk_retries = kwargs.pop("retries", 0)
        config.dingtalk_at_mobiles = kwargs.pop("at_mobiles", [])
        for key, value in kwargs.items():
            setattr(config, key, value)
        return config

    def test_send_markdown_ok(self) -> None:
        transport = FakeDingTalkTransport()
        client = DingTalkClient(
            self.make_config(),
            transport=transport,
            clock=lambda: 1700000000000,
            sleep=lambda _: None,
        )
        result = client.send_markdown("标题", "正文")
        self.assertEqual(result["errcode"], ERR_OK)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(transport.calls[0]["method"], "POST")

    def test_missing_webhook_raises(self) -> None:
        config = self.make_config()
        config.dingtalk_webhook = ""
        client = DingTalkClient(config, transport=FakeDingTalkTransport())
        with self.assertRaises(DingTalkError):
            client.send_markdown("t", "x")

    def test_error_code_raises_with_hint(self) -> None:
        transport = FakeDingTalkTransport(
            [HttpResponse(200, encode_json({"errcode": 310000, "errmsg": "sign not match"}))]
        )
        client = DingTalkClient(self.make_config(), transport=transport, sleep=lambda _: None)
        with self.assertRaises(DingTalkError) as ctx:
            client.send_markdown("t", "x")
        self.assertEqual(ctx.exception.code, 310000)
        self.assertIn("加签", str(ctx.exception))

    def test_retry_on_rate_limit_then_success(self) -> None:
        transport = FakeDingTalkTransport(
            [
                HttpResponse(200, encode_json({"errcode": 130101, "errmsg": "too fast"})),
                HttpResponse(200, encode_json({"errcode": 0, "errmsg": "ok"})),
            ]
        )
        delays = []
        client = DingTalkClient(
            self.make_config(retries=2),
            transport=transport,
            sleep=delays.append,
        )
        client.send_markdown("t", "x")
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(len(delays), 1)

    def test_no_retry_on_sign_error(self) -> None:
        """配置类错误不该重试，避免刷屏。"""
        transport = FakeDingTalkTransport(
            [HttpResponse(200, encode_json({"errcode": 310000, "errmsg": "bad sign"}))]
            * 5
        )
        client = DingTalkClient(
            self.make_config(retries=3), transport=transport, sleep=lambda _: None
        )
        with self.assertRaises(DingTalkError):
            client.send_markdown("t", "x")
        self.assertEqual(len(transport.calls), 1)

    def test_retries_exhausted_raises(self) -> None:
        transport = FakeDingTalkTransport(
            [HttpResponse(500, b"oops")] * 5
        )
        client = DingTalkClient(
            self.make_config(retries=1), transport=transport, sleep=lambda _: None
        )
        with self.assertRaises(DingTalkError):
            client.send_markdown("t", "x")
        self.assertEqual(len(transport.calls), 2)

    def test_at_mobile_injected_into_body(self) -> None:
        transport = FakeDingTalkTransport()
        client = DingTalkClient(
            self.make_config(at_mobiles=["13800000000"]),
            transport=transport,
            sleep=lambda _: None,
        )
        client.send_markdown("t", "正文")
        body = transport.calls[0]["body"].decode("utf-8")
        self.assertIn("13800000000", body)


# --------------------------------------------------------------------------
# formatter
# --------------------------------------------------------------------------
class FormatterTests(unittest.TestCase):
    def test_render_new_event(self) -> None:
        text = render_event(Event(kind=EVENT_NEW, item=make_item()))
        self.assertIn("🆕", text)
        self.assertIn("Bug #1", text)
        self.assertIn("http://zentao.example.com/bug-view-1.html", text)

    def test_render_changed_event_lists_diffs(self) -> None:
        item = make_item(status="resolved")
        changes = [Change(field="status", label="状态", old="active", new="resolved")]
        text = render_event(Event(kind=EVENT_CHANGED, item=item, changes=changes))
        self.assertIn("🔔", text)
        self.assertIn("active → resolved", text)

    def test_render_baseline_event(self) -> None:
        text = render_event(Event(kind=EVENT_BASELINE, item=make_item()))
        self.assertIn("📌", text)

    def test_compose_title_uses_prefix(self) -> None:
        config = Config()
        config.title_prefix = "值班提醒"
        title = compose_title(config, [Event(kind=EVENT_NEW, item=make_item())])
        self.assertTrue(title.startswith("值班提醒"))
        self.assertIn("1 条", title)

    def test_chunk_events_by_count(self) -> None:
        events = [Event(kind=EVENT_NEW, item=make_item(str(i))) for i in range(5)]
        batches = chunk_events(events, max_items=2)
        self.assertEqual([len(b) for b in batches], [2, 2, 1])

    def test_chunk_events_by_bytes(self) -> None:
        events = [Event(kind=EVENT_NEW, item=make_item(str(i), title="x" * 200)) for i in range(4)]
        batches = chunk_events(events, max_items=100, max_bytes=600)
        self.assertGreater(len(batches), 1)
        self.assertEqual(sum(len(b) for b in batches), 4)

    def test_build_messages_contains_event_keys(self) -> None:
        config = Config()
        config.max_items_per_message = 2
        events = [Event(kind=EVENT_NEW, item=make_item(str(i))) for i in range(3)]
        messages = build_messages(config, events)
        self.assertEqual(len(messages), 2)
        keys = [k for m in messages for k in m["event_keys"]]
        self.assertEqual(sorted(keys), ["bug:0", "bug:1", "bug:2"])

    def test_build_messages_respects_max_messages_per_run(self) -> None:
        config = Config()
        config.max_items_per_message = 1
        config.max_messages_per_run = 2
        events = [Event(kind=EVENT_NEW, item=make_item(str(i))) for i in range(5)]
        messages = build_messages(config, events)
        self.assertEqual(len(messages), 2)

    def test_build_messages_empty(self) -> None:
        self.assertEqual(build_messages(Config(), []), [])


# --------------------------------------------------------------------------
# store
# --------------------------------------------------------------------------
class StoreTests(unittest.TestCase):
    def test_save_and_get_item(self) -> None:
        store = temp_store(self)
        item = make_item("1")
        store.save_item(item)
        record = store.get_item(item.key)
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["fingerprint"], item.fingerprint)
        self.assertEqual(record["snapshot"]["status"], "active")

    def test_get_missing_returns_none(self) -> None:
        store = temp_store(self)
        self.assertIsNone(store.get_item("bug:404"))
        self.assertIsNone(store.get_snapshot("bug:404"))

    def test_upsert_updates_fingerprint(self) -> None:
        store = temp_store(self)
        store.save_item(make_item("1"))
        updated = make_item("1", status="resolved")
        store.save_item(updated)
        self.assertEqual(store.get_fingerprint("bug:1"), updated.fingerprint)
        self.assertEqual(store.count_items(), 1)

    def test_pushes_idempotency(self) -> None:
        store = temp_store(self)
        self.assertFalse(store.was_pushed("k1"))
        store.record_push("k1", "new", "msg")
        self.assertTrue(store.was_pushed("k1"))
        self.assertEqual(store.count_pushes(), 1)

    def test_record_pushes_bulk(self) -> None:
        store = temp_store(self)
        store.record_pushes(
            [
                {"event_key": "a", "kind": "new", "message": "m"},
                {"event_key": "b", "kind": "changed", "message": "m"},
                {"event_key": "", "kind": "x", "message": "skip"},
            ]
        )
        self.assertEqual(store.count_pushes(), 2)

    def test_meta(self) -> None:
        store = temp_store(self)
        self.assertIsNone(store.get_meta("baseline_done"))
        store.set_meta("baseline_done", "1")
        self.assertEqual(store.get_meta("baseline_done"), "1")
        store.set_meta("baseline_done", "2")
        self.assertEqual(store.get_meta("baseline_done"), "2")

    def test_meta_no_overwrite(self) -> None:
        store = temp_store(self)
        store.set_meta("k", "first", overwrite=False)
        store.set_meta("k", "second", overwrite=False)
        self.assertEqual(store.get_meta("k"), "first")

    def test_readonly_cannot_write(self) -> None:
        store = temp_store(self)
        store.save_item(make_item("1"))
        path = store.path

        readonly = StateStore(path, readonly=True)
        readonly.connect()
        try:
            self.assertEqual(readonly.count_items(), 1)
            with self.assertRaises(StoreError):
                readonly.save_item(make_item("2"))
            with self.assertRaises(StoreError):
                readonly.set_meta("x", "y")
            with self.assertRaises(StoreError):
                readonly.record_push("k")
        finally:
            readonly.close()

    def test_readonly_missing_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "nope.db", readonly=True)
            with self.assertRaises(StoreError):
                store.connect()

    def test_readonly_does_not_create_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nope.db"
            store = StateStore(path, readonly=True)
            with self.assertRaises(StoreError):
                store.connect()
            self.assertFalse(path.exists())


class VersionTests(unittest.TestCase):
    def test_version_string(self) -> None:
        self.assertTrue(__version__)


if __name__ == "__main__":
    unittest.main()

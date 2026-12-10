"""命令行入口。

子命令设计（``python -m ztnotify <子命令>``）：

    init     创建状态库并写入初始基线（不推送），之后才可能有「新增」通知
    once     扫描一轮：拉取 → 比对 → 推送
    run      常驻循环，按 ZT_POLL_INTERVAL 反复扫描
    check    只校验配置与连通性（禅道登录 + 钉钉可选自检），不推送业务消息
    test     向钉钉发一条测试消息，验证 webhook / 加签是否正确
    dump     打印状态库里已有的条目与推送记录（只读，不建库）

所有子命令共用 ``--env-file`` / ``--dry-run`` / ``-v`` 等选项，命令行参数
优先级高于环境变量。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import __version__
from .config import Config
from .dingtalk import DingTalkClient, DingTalkError
from .scanner import ScanResult, Scanner
from .store import StateStore, StoreError
from .zentao_client import ZentaoClient, ZentaoError

logger = logging.getLogger("ztnotify")

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_CONFIG = 2


# --------------------------------------------------------------------------
# 日志
# --------------------------------------------------------------------------
def setup_logging(verbose: bool = False) -> None:
    """统一日志格式；-v 打开 DEBUG。"""
    level = logging.DEBUG if verbose else logging.INFO
    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s | %(message)s", "%Y-%m-%d %H:%M:%S"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)


# --------------------------------------------------------------------------
# 配置装配
# --------------------------------------------------------------------------
def load_config(args: argparse.Namespace) -> Config:
    """按「命令行 > 环境变量 > .env」的优先级构建配置。"""
    overrides: Dict[str, str] = {}

    # 命令行显式给出的参数覆盖环境变量
    if getattr(args, "base_url", None):
        overrides["ZT_BASE_URL"] = args.base_url
    if getattr(args, "token", None):
        overrides["ZT_TOKEN"] = args.token
    if getattr(args, "account", None):
        overrides["ZT_ACCOUNT"] = args.account
    if getattr(args, "password", None):
        overrides["ZT_PASSWORD"] = args.password
    if getattr(args, "webhook", None):
        overrides["DINGTALK_WEBHOOK"] = args.webhook
    if getattr(args, "secret", None):
        overrides["DINGTALK_SECRET"] = args.secret
    if getattr(args, "state_db", None):
        overrides["ZT_STATE_DB"] = args.state_db
    if getattr(args, "kinds", None):
        overrides["ZT_MONITOR_KINDS"] = args.kinds
    if getattr(args, "interval", None):
        overrides["ZT_POLL_INTERVAL"] = str(args.interval)
    if getattr(args, "dry_run", False):
        overrides["ZT_DRY_RUN"] = "1"
    if getattr(args, "title_prefix", None):
        overrides["ZT_TITLE_PREFIX"] = args.title_prefix
    if getattr(args, "notify_on_baseline", False):
        overrides["ZT_NOTIFY_ON_BASELINE"] = "1"

    env_file = getattr(args, "env_file", None)
    return Config.load(env_file=env_file, overrides=overrides)


def report_config_problems(config: Config, *, require_dingtalk: bool = True) -> List[str]:
    """校验并打印配置问题，返回问题列表。"""
    problems = config.validate(require_dingtalk=require_dingtalk)
    if problems:
        logger.error("配置有问题，共 %d 项：", len(problems))
        for problem in problems:
            logger.error("  - %s", problem)
    return problems


# --------------------------------------------------------------------------
# 子命令实现
# --------------------------------------------------------------------------
def cmd_init(args: argparse.Namespace) -> int:
    """建立基线：把当前所有条目记为已知，不推送。

    这样第一次跑 ``once`` 时不会把历史条目全当「新增」刷屏。
    """
    config = load_config(args)
    if report_config_problems(config, require_dingtalk=False):
        return EXIT_CONFIG

    store = StateStore(config.state_db_path(args.workdir))
    scanner = Scanner(config, store=store)
    try:
        with store:
            stats = scanner.build_baseline(dry_run=config.dry_run)
    except (ZentaoError, StoreError) as exc:
        logger.error("建立基线失败：%s", exc)
        return EXIT_FAIL
    finally:
        store.close()

    logger.info(
        "基线完成：扫描 %d 条，新记入 %d 条，已存在 %d 条（状态库 %s）",
        stats.scanned,
        stats.recorded,
        stats.skipped,
        store.path,
    )
    if stats.recorded == 0 and stats.scanned == 0:
        logger.warning("没有拉到任何条目，请检查 ZT_MONITOR_KINDS / ZT_PRODUCT_IDS / 权限")
    return EXIT_OK


def cmd_once(args: argparse.Namespace) -> int:
    """执行一轮扫描。"""
    config = load_config(args)
    if report_config_problems(config):
        return EXIT_CONFIG

    logger.info("%s", config.describe())
    store = StateStore(config.state_db_path(args.workdir))
    scanner = Scanner(config, store=store)
    try:
        with store:
            result = scanner.scan_once()
    except ZentaoError as exc:
        logger.error("拉取禅道数据失败：%s", exc)
        return EXIT_FAIL
    except StoreError as exc:
        logger.error("状态库操作失败：%s", exc)
        return EXIT_FAIL
    finally:
        store.close()

    _log_result(result)
    return EXIT_OK if not result.failed_messages else EXIT_FAIL


def cmd_run(args: argparse.Namespace) -> int:
    """常驻循环。Ctrl+C 退出。"""
    config = load_config(args)
    if report_config_problems(config):
        return EXIT_CONFIG

    interval = max(10, int(args.interval or config.poll_interval))
    logger.info("进入常驻模式，每 %d 秒扫描一次（Ctrl+C 退出）", interval)

    store = StateStore(config.state_db_path(args.workdir))
    scanner = Scanner(config, store=store)
    rounds = 0
    # 允许 --max-rounds 方便计划任务里做有限轮次
    max_rounds = int(getattr(args, "max_rounds", 0) or 0)

    try:
        with store:
            while True:
                rounds += 1
                try:
                    result = scanner.scan_once()
                    _log_result(result)
                except (ZentaoError, StoreError) as exc:
                    # 单轮失败不应该让常驻进程退出
                    logger.error("本轮扫描失败：%s", exc)

                if max_rounds and rounds >= max_rounds:
                    logger.info("已达到 --max-rounds %d，退出", max_rounds)
                    break
                time.sleep(interval)
    except KeyboardInterrupt:
        logger.info("收到中断信号，退出（共 %d 轮）", rounds)
    finally:
        store.close()
    return EXIT_OK


def cmd_check(args: argparse.Namespace) -> int:
    """只做配置与连通性自检，不推送业务消息。"""
    config = load_config(args)
    if report_config_problems(config, require_dingtalk=False):
        return EXIT_CONFIG

    logger.info("%s", config.describe())

    # 1) 禅道登录
    try:
        client = ZentaoClient(config)
        client.ensure_login()
        logger.info("✔ 禅道认证通过（%s）", config.zentao_base_url)
    except ZentaoError as exc:
        logger.error("✘ 禅道认证失败：%s", exc)
        return EXIT_FAIL

    # 2) 拉一小批数据确认接口可用（只取第一页，不写库）
    try:
        items = client.fetch_all(kinds=config.monitor_kinds[:1])
        logger.info("✔ 拉取抽样完成，取得 %d 条（类型 %s）", len(items), config.monitor_kinds[0])
    except ZentaoError as exc:
        logger.error("✘ 拉取抽样失败：%s", exc)
        return EXIT_FAIL

    # 3) 钉钉地址是否配置（不实际发送）
    if config.dingtalk_webhook:
        logger.info("✔ 已配置钉钉 webhook（加签：%s）", "开" if config.dingtalk_secret else "关")
    elif config.dry_run:
        logger.info("· dry-run 模式，未配置钉钉 webhook 也可运行")
    else:
        logger.warning("· 未配置钉钉 webhook，正式推送会被跳过")

    logger.info("自检通过。")
    return EXIT_OK


def cmd_test(args: argparse.Namespace) -> int:
    """发一条测试消息，验证 webhook 和加签。"""
    config = load_config(args)
    # 这个命令必须真的能发出去才有意义
    problems = config.validate(require_dingtalk=True)
    if problems:
        for problem in problems:
            logger.error("  - %s", problem)
        return EXIT_CONFIG

    title = f"{config.title_prefix or '禅道提醒'} · 连通性测试"
    text = (
        f"### {title}\n\n"
        f"- 时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"- 版本：ztnotify {__version__}\n"
        f"- 监控类型：{', '.join(config.monitor_kinds) or '(未配置)'}\n"
        f"- 状态库：`{config.state_db}`\n\n"
        "如果你看到这条消息，说明 webhook 与加签配置正确。"
    )

    client = DingTalkClient(config)
    try:
        client.send_markdown(title, text, at_all=False, inject_mentions=False)
    except DingTalkError as exc:
        logger.error("✘ 钉钉发送失败：%s", exc)
        return EXIT_FAIL
    logger.info("✔ 测试消息已发送，请到钉钉群确认。")
    return EXIT_OK


def cmd_dump(args: argparse.Namespace) -> int:
    """只读查看状态库，方便排查。"""
    config = load_config(args)
    path = config.state_db_path(args.workdir)
    store = StateStore(path, readonly=True)
    try:
        with store:
            items = store.list_items(kind=getattr(args, "kind", None), limit=int(args.limit))
            payload: Dict[str, Any] = {
                "state_db": str(path),
                "schema_version": store.get_meta("schema_version", ""),
                "baseline_at": store.get_meta("baseline_at", ""),
                "items_total": store.count_items(),
                "pushes_total": store.count_pushes(),
                "items": items,
            }
    except StoreError as exc:
        logger.error("读取状态库失败：%s", exc)
        logger.error("提示：先执行 `python -m ztnotify init` 建立基线")
        return EXIT_FAIL
    finally:
        store.close()

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_OK

    print(f"状态库：{payload['state_db']}")
    print(f"schema：{payload['schema_version'] or '(未知)'}  基线时间：{payload['baseline_at'] or '(未建立)'}")
    print(f"条目：{payload['items_total']}  推送记录：{payload['pushes_total']}")
    if not payload["items"]:
        print("(状态库为空)")
        return EXIT_OK
    print("-" * 78)
    for row in payload["items"]:
        print(f"{row['key']:<14} {row['title'][:40]:<42} {row['updated_at']}")
    return EXIT_OK


# --------------------------------------------------------------------------
# 结果输出
# --------------------------------------------------------------------------
def _log_result(result: ScanResult) -> None:
    """把一轮扫描的结果打成人类可读的日志。"""
    logger.info(
        "本轮结果：扫描 %d 条 / 新增 %d / 变更 %d / 推送 %d 条消息（%d 个事件）/ 失败 %d",
        result.scanned,
        result.new_count,
        result.changed_count,
        result.pushed_messages,
        result.pushed_events,
        result.failed_messages,
    )
    if result.baseline_created:
        logger.info("已建立首次基线（本轮不推送历史条目），下次扫描开始通知新增")
    if result.skipped_pushed:
        logger.info("跳过已推送过的 %d 个事件（幂等保护）", result.skipped_pushed)
    if result.deferred_events:
        logger.info("有 %d 个事件超出单轮推送上限，留到下一轮", result.deferred_events)
    for note in result.notes:
        logger.info("%s", note)


# --------------------------------------------------------------------------
# argparse
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ztnotify",
        description="禅道 Bug / 任务 / 需求变更 → 钉钉群机器人通知",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python -m ztnotify init -e .env\n"
            "  python -m ztnotify check -e .env\n"
            "  python -m ztnotify test -e .env\n"
            "  python -m ztnotify once -e .env\n"
            "  python -m ztnotify run -e .env -i 300\n"
            "  python -m ztnotify dump --json\n"
        ),
    )
    parser.add_argument("--version", action="version", version=f"ztnotify {__version__}")

    # 所有子命令共用
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-e", "--env-file", help="配置文件路径（默认自动查找 .env）")
    common.add_argument("-w", "--workdir", default=None, help="工作目录（用于解析相对状态库路径）")
    common.add_argument("-v", "--verbose", action="store_true", help="输出 DEBUG 日志")
    common.add_argument("--dry-run", action="store_true", help="只打印不推送，也不写入推送记录")
    common.add_argument("--base-url", help="禅道地址，如 http://zentao.example.com")
    common.add_argument("--token", help="禅道 API token（与账号密码二选一）")
    common.add_argument("--account", help="禅道账号")
    common.add_argument("--password", help="禅道密码")
    common.add_argument("--webhook", help="钉钉机器人 webhook 完整地址")
    common.add_argument("--secret", help="钉钉机器人加签密钥")
    common.add_argument("--state-db", help="状态库路径")
    common.add_argument("--kinds", help="监控类型，逗号分隔：bug,task,story")
    common.add_argument("--title-prefix", help="钉钉消息标题前缀")

    subparsers = parser.add_subparsers(dest="command", metavar="<子命令>")

    p_init = subparsers.add_parser("init", parents=[common], help="建立基线（不推送）")
    p_init.set_defaults(func=cmd_init)

    p_once = subparsers.add_parser("once", parents=[common], help="执行一轮扫描并推送")
    p_once.set_defaults(func=cmd_once)

    p_run = subparsers.add_parser("run", parents=[common], help="常驻循环扫描")
    p_run.add_argument("-i", "--interval", type=int, help="轮询间隔秒数（默认取 ZT_POLL_INTERVAL）")
    p_run.add_argument("--max-rounds", type=int, default=0, help="最多跑几轮后退出（0=不限）")
    p_run.set_defaults(func=cmd_run)

    p_check = subparsers.add_parser("check", parents=[common], help="校验配置与连通性")
    p_check.set_defaults(func=cmd_check)

    p_test = subparsers.add_parser("test", parents=[common], help="发送一条钉钉测试消息")
    p_test.set_defaults(func=cmd_test)

    p_dump = subparsers.add_parser("dump", parents=[common], help="查看状态库内容（只读）")
    p_dump.add_argument("--kind", choices=["bug", "task", "story"], help="只看某一类型")
    p_dump.add_argument("--limit", type=int, default=50, help="最多显示多少条（默认 50）")
    p_dump.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_dump.set_defaults(func=cmd_dump)

    # init / once / run 相关的新增开关
    for sub in (p_init, p_once, p_run):
        sub.add_argument(
            "--notify-on-baseline",
            action="store_true",
            help="首次建立基线时也推送（默认不推送历史条目）",
        )

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_CONFIG

    setup_logging(verbose=getattr(args, "verbose", False))
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return EXIT_CONFIG
    return int(func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

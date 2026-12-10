# ztnotify — 禅道 → 钉钉群机器人通知

监控禅道里的 **Bug / 任务 / 需求**，一旦有**新增**或**关键字段变更**，就推送到钉钉群。

- 纯标准库实现，无第三方依赖（Python 3.9+，用到 `Protocol` 与 `X | Y` 语法）
- 全链路离线可测：HTTP 传输层可注入假实现，单元测试不联网
- 幂等不刷屏：**先推送成功、再落库**；同一事件只通知一次

---

## 它解决什么问题

禅道本身有邮件/消息通知，但很难做到「按团队关心的字段变化，汇总成一条清爽的钉钉消息」。这个工具把流程拆成两步：

1. 按配置把禅道条目统一成 `Item`，算出**关注字段**的指纹；
2. 与本地 sqlite 里的上一次快照比对，只对**真正变化**的字段发通知。

关注字段（`models.WATCHED_FIELDS`）：状态、指派给、标题、严重程度、优先级、阶段、截止日期、由谁解决、解决方案。禅道内部字段（编辑时间、备注计数等）频繁抖动但无意义，因此不参与比对。

---

## 快速开始

```bash
# 1. 准备配置
cp .env.example .env
# 编辑 .env，至少填 ZT_BASE_URL / ZT_ACCOUNT / ZT_PASSWORD / DINGTALK_WEBHOOK

# 2. 建立基线（把当前所有条目记为已知，不推送）
python -m ztnotify init -e .env

# 3. 自检（禅道登录 + 拉取抽样，不发业务消息）
python -m ztnotify check -e .env

# 4. 发一条钉钉测试消息，验证 webhook / 加签
python -m ztnotify test -e .env

# 5. 扫描一轮
python -m ztnotify once -e .env

# 6. 常驻运行，每 300 秒一轮
python -m ztnotify run -e .env -i 300
```

**务必先执行 `init`。** 否则第一次 `once` 会把所有历史条目当成「新增」一次性刷屏。

### 不想真的发消息

```bash
python -m ztnotify once -e .env --dry-run
```

`--dry-run` 只把渲染后的 markdown 打到终端，**不发送、不写推送记录、不更新快照**。

---

## 子命令

| 命令 | 作用 |
|---|---|
| `init` | 建立基线，把当前条目记为已知，不推送 |
| `once` | 扫描一轮：拉取 → 过滤 → 比对 → 去重 → 推送 → 入库 |
| `run` | 常驻循环，按 `ZT_POLL_INTERVAL` 反复扫描；`--max-rounds N` 可限制轮次 |
| `check` | 只校验配置与连通性（禅道登录 + 拉取抽样），不发业务消息 |
| `test` | 向钉钉发一条测试消息，验证 webhook 与加签 |
| `dump` | 只读查看状态库内容；`--json` 便于脚本消费 |

通用选项：`-e/--env-file`、`-w/--workdir`、`-v/--verbose`、`--dry-run`、`--base-url`、`--token`、`--account`、`--password`、`--webhook`、`--secret`、`--state-db`、`--kinds`、`--title-prefix`。

命令行参数优先级高于环境变量与 `.env` 文件。

---

## 配置项

优先级：**默认值 < `.env` 文件 < 进程环境变量 < 命令行参数**。

### 禅道

| 变量 | 默认 | 说明 |
|---|---|---|
| `ZT_BASE_URL` | — | 禅道地址，如 `http://zentao.example.com`（必填） |
| `ZT_ACCOUNT` / `ZT_PASSWORD` | — | 账号密码，用于换 token |
| `ZT_TOKEN` | — | 也可直接给 token，此时不再登录 |
| `ZT_VERIFY_SSL` | `true` | 内网自签证书可设 `false` |
| `ZT_TIMEOUT` | `20` | 单次请求超时秒数 |
| `ZT_PAGE_SIZE` | `100` | 分页大小 |
| `ZT_MAX_PAGES` | `50` | 单类型最多翻多少页，防失控 |
| `ZT_PRODUCT_IDS` | 空 | 限定产品，逗号分隔；为空走全局接口 |
| `ZT_EXECUTION_IDS` | 空 | 限定执行/迭代（任务按此维度拉取更准确） |

### 监控范围

| 变量 | 默认 | 说明 |
|---|---|---|
| `ZT_MONITOR_KINDS` | `bug,task` | 可选 `bug` / `task` / `story` |
| `ZT_ONLY_ASSIGNED_TO` | 空 | 只关心指派给这些人的条目；`*` 表示不限 |
| `ZT_IGNORE_STATUSES` | `closed` | 命中这些状态的条目不处理 |

### 钉钉

| 变量 | 默认 | 说明 |
|---|---|---|
| `DINGTALK_WEBHOOK` | — | 群机器人 webhook 完整地址（含 `access_token=`） |
| `DINGTALK_SECRET` | 空 | 机器人开启「加签」时的密钥；用关键字校验则留空 |
| `DINGTALK_AT_MOBILES` | 空 | 需要 @ 的手机号，逗号分隔 |
| `DINGTALK_AT_ALL` | `false` | 是否 @所有人 |
| `DINGTALK_TIMEOUT` | `10` | 推送超时秒数 |
| `DINGTALK_RETRIES` | `2` | 失败重试次数（仅限流/繁忙/5xx/网络错误才重试） |

### 运行

| 变量 | 默认 | 说明 |
|---|---|---|
| `ZT_STATE_DB` | `state/ztnotify.db` | 状态库路径，相对路径基于 `--workdir` |
| `ZT_POLL_INTERVAL` | `300` | 常驻模式轮询间隔秒数（最小 10） |
| `ZT_MAX_ITEMS_PER_MESSAGE` | `8` | 单条消息最多放几个事件 |
| `ZT_MAX_MESSAGES_PER_RUN` | `5` | 单轮最多发几条消息，超出的留到下一轮（防限流） |
| `ZT_TITLE_PREFIX` | `禅道提醒` | 钉钉消息标题前缀 |
| `ZT_NOTIFY_ON_BASELINE` | `false` | 首次基线是否也推送；默认不推送，避免刷屏 |
| `ZT_LOG_LEVEL` | `INFO` | 日志级别 |
| `ZT_DRY_RUN` | `false` | 全局 dry-run |

---

## 钉钉机器人配置要点

1. 钉钉群 → 群设置 → 智能群助手 → 添加机器人 → **自定义**
2. 安全设置二选一：
   - **加签**：复制密钥填到 `DINGTALK_SECRET`（推荐）
   - **自定义关键字**：消息标题里必须含该关键字，可把 `ZT_TITLE_PREFIX` 设成它
3. 若开了 **IP 白名单**，需把运行机器的出口 IP 加进去，否则报 `errcode=310001`

签名算法：`HMAC-SHA256(key=secret, data="timestamp\nsecret")` → Base64 → URL 编码。`dingtalk.signed_url()` 已处理，注意 sign 值不能再被 urlencode 二次编码。

---

## 幂等与去重

事件幂等键 = `事件类型:条目键:关注字段指纹前16位`，例如：

```
changed:bug:12:3f9a1c04de77b251
```

推送流水记在 `pushes` 表。同一键只会推送一次；字段再次变化时指纹变了，才会产生新通知。

**关键设计：先推送成功、再落库。** 某条消息发送失败时，它对应的事件既不写入 `pushes`，也不更新 `items` 快照，因此下一轮会自动重试——不丢告警，也不重复刷屏。

单轮消息数受 `ZT_MAX_MESSAGES_PER_RUN` 限制，超出部分自动留到下一轮。

---

## 状态库

sqlite，三张表：

| 表 | 内容 |
|---|---|
| `items` | 每个条目一行：关注字段快照（JSON）+ 指纹 + 更新时间 |
| `pushes` | 推送流水：事件键 + 类型 + 消息摘要 |
| `meta` | 元信息：`schema_version`、`baseline_done`、`last_run_at` |

`dump` 以只读模式（`mode=ro`）打开，库不存在时报错而不会误建。想重来一遍就删掉库文件，重新 `init`。

---

## 代码结构

```
ztnotify/
  config.py         配置加载（.env / 环境变量 / 命令行），纯标准库
  models.py         Item / Event / Change，关注字段指纹与 diff
  transport.py      HTTP 传输层（urllib），Protocol 定义，可注入假实现
  zentao_client.py  禅道 REST v1 客户端：登录、分页拉取、响应信封兼容
  dingtalk.py       钉钉机器人：加签、markdown、errcode 翻译、有限重试
  formatter.py      事件 → markdown，按条数与字节预算双约束分批
  store.py          sqlite 状态库（快照 / 推送流水 / meta），支持只读
  scanner.py        编排：拉取 → 过滤 → 比对 → 去重 → 推送 → 入库
  cli.py            argparse 子命令
  __main__.py       python -m ztnotify 入口
tests/
  test_core.py      配置、模型、加签、分批、状态库
  test_pipeline.py  端到端：基线 → 新增 → 变更 → 去重 → dry-run → 失败重试
```

分层原则：只有 `transport.py` 碰网络；`formatter` / `store` 不碰网络；`scanner` 通过注入的 `zentao` / `dingtalk` / `store` 编排，因此测试可完全离线。

---

## 测试

```bash
python -m unittest discover -s tests -v
```

全部使用假 transport，不发起任何网络请求，也不需要真实禅道或钉钉。

---

## 部署

### Windows 计划任务

```bat
cd /d D:\ztnotify
python -m ztnotify once -e .env
```

建议把 `.env` 里的 `ZT_POLL_INTERVAL` 与任务周期对齐。

### 常驻运行

```bash
python -m ztnotify run -e .env -i 300
```

单轮失败不会让进程退出（常驻模式捕获异常继续下一轮），适合配合 systemd / Supervisor 托管。

---

## 常见问题

**首次运行就收到大量通知**
没先跑 `init`。停掉任务、删掉状态库、重新 `init` 即可。

**`errcode=310000`**
加签失败。检查 `DINGTALK_SECRET` 是否与该机器人一致；如果机器人用关键字校验，就不要填 secret。

**`errcode=130101`**
被限流。调大 `ZT_POLL_INTERVAL`，或减小 `ZT_MAX_ITEMS_PER_MESSAGE` / `ZT_MAX_MESSAGES_PER_RUN`。

**`HTTP 404` 拉取失败**
禅道版本可能不支持 REST v1（`/api.php/v1`）。`check` 子命令会明确指出。

**拉不到数据但认证成功**
检查 `ZT_PRODUCT_IDS` / `ZT_EXECUTION_IDS` 是否配错，以及账号对这些产品/执行的可见权限。

**想核对某条目为什么没通知**
`python -m ztnotify dump` 看快照；再用 `dump --json` 对照禅道页面上的关注字段。

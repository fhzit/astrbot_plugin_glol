# astrbot_plugin_glol

网上桂林（桂林OL，<https://glol.rcpd.cc>）的 AstrBot 数据助手：在白名单群里查联机在线人数、今日访客、用户总数，并把玩家新提交的反馈自动推送到群里。

插件只做**只读** HTTP 请求，不落业务数据、不改站点状态。

## 功能

| 指令 | 作用 |
|---|---|
| `/桂林`（别名 `/glol`、`/桂林数据`、`/桂林在线`、`/在线人数`） | 联机在线人数、全站在线、今日访客、用户总数、24 小时新增、待处理反馈数 |
| `/桂林反馈`（别名 `/glol反馈`） | 查看待处理反馈队列（标题、类型、状态、提交人、时间） |
| `/桂林状态`（别名 `/glol状态`） | 自检：接口是否连通、账号/令牌是否配置、推送目标数量 |
| `/桂林目标`（别名 `/glol目标`） | 返回当前会话标识，用于填写白名单与推送配置 |

自动推送：按配置间隔拉取反馈队列，把**新**的反馈推送到白名单群。同一条反馈的同一个状态只推一次；`需要补充信息`（need_info）与 `刚提交`（submitted）各推一次，因为这两种状态都值得提醒。

## 数据来源

| 数据 | 接口 | 凭证 |
|---|---|---|
| 联机在线人数 / 全站在线 | `GET /api/live` → `{online, mp}` | 无（公开只读） |
| 用户总数 / 24 小时新增 / 待处理反馈 | `GET /api/admin/stats` | 管理员账号（`admin_email` + `admin_password`） |
| 今日访客 | `GET /api/admin/overview?from=..&to=..`（`visitors.current`） | 同上 |
| 反馈队列 | `GET /api/bridge/pending` | `bridge_token`（站点 `BRIDGE_TOKEN`） |

两点必须说清楚，否则很容易误判：

- **`online` 与 `mp` 不是一回事。** `mp` 是联机服上真正 join 的玩家数（首页「联机模式」卡用的就是它），`online` 是 5 分钟内上报过的活跃会话（含只逛网页的人）。插件分两行显示，不混用。
- **今日访客与用户总数没有公开接口。** 站点后台 `/api/admin/*` 需要 `role=admin` 的会话，所以插件用一个管理员账号登录一次、缓存 `glol_session`，401 时自动续期。没有配置账号时这两项显示「—」，其余数据照常查。登录连续失败会退避 5 分钟，避免把站点登录限流/账号锁定打满。

`bridge_token` 在站点上是能给反馈改状态的令牌，插件只用它发 `GET /api/bridge/pending`，从不写回。若你不想把该令牌给机器人，可以留空：数据查询不受影响，只是没有自动推送与 `/桂林反馈`。

## 安装

1. 把本仓库放进 AstrBot 的 `data/plugins/` 目录（或用面板的「从仓库安装」）。
2. 在面板里填配置（见下）。
3. 重载插件。Docker 部署的 AstrBot 改配置后需要重启或从面板重载插件才会生效。

依赖只有 `aiohttp`（AstrBot 自身已带）。

## 配置

| 字段 | 默认 | 说明 |
|---|---|---|
| `base_url` | `https://glol.rcpd.cc` | 站点根地址，不带末尾斜杠 |
| `group_ids` | 空 | 授权群号白名单，逗号/换行分隔。QQ 填纯群号，QQ 官方机器人填群 openid |
| `allow_private` | `true` | 是否允许私聊查询；自动推送始终只发群聊 |
| `admin_email` / `admin_password` | 空 | 站点管理员账号；留空则今日访客与用户总数不可用 |
| `bridge_token` | 空 | 站点 `BRIDGE_TOKEN`；留空则关闭自动推送与 `/桂林反馈` |
| `feedback_push` | `true` | 自动推送总开关 |
| `feedback_poll_seconds` | `120` | 轮询间隔，允许 30-3600；`0` = 不轮询 |
| `feedback_push_statuses` | `submitted,need_info` | 推哪些状态 |
| `feedback_push_limit` | `5` | 单轮最多推几条，避免积压后刷屏 |
| `feedback_max_chars` | `300` | 反馈正文截断长度 |
| `push_existing_on_first_run` | `false` | 首次连上时是否把历史积压全部推出来（默认只记不发） |
| `push_umos` | 空 | 额外推送会话，形如 `aiocqhttp:GroupMessage:123456789` |
| `platform_id` | `aiocqhttp` | 仅用于把群号拼成推送会话 |
| `request_timeout_seconds` | `10` | 单次请求超时 |
| `cache_seconds` | `30` | 查询结果缓存，`0` = 每次都实时取 |
| `message_prefix` | `网上桂林` | 每条回复/推送首行，留空则不加 |
| `format_style` | `plain` | `plain` 适合 QQ；`markdown` 适合 Telegram/飞书/Discord |

### 怎么让主动推送找到群

主动推送要的是 AstrBot 的 `unified_msg_origin`（`平台实例ID:GroupMessage:会话ID`），它不一定等于群号（QQ 官方适配器的会话 ID 是 openid）。插件按这个顺序找目标：

1. 配置里的 `push_umos`；
2. **在白名单群里发过一次指令**后自动记住的真实会话标识（落盘到插件数据目录，重启不丢）；
3. 用 `platform_id` + 群号拼出来的会话。

所以最省事的做法是：把群号填进 `group_ids`，然后在那几个群里各自发一次 `/桂林目标`。回执里会显示该群的会话标识，插件同时把它记下来了。

## 首次上线的行为

默认 `push_existing_on_first_run=false`：插件第一次连上反馈队列时，会把**当时已有的**待推记录直接记为「已推送」，不发消息——否则站点当前积压的反馈会一次性刷屏。之后只推新出现的记录。想连历史一起推就把它打开。

## 开发与测试

```sh
python3 -m venv .venv
.venv/bin/pip install pytest aiohttp
.venv/bin/python -m pytest tests/ -q
```

测试用本地 aiohttp 服务模拟站点接口（公开接口、管理员登录与续期、反馈队列），不连生产。

## 已知限制

- 站点后台聚合查询在高峰期较慢（20 秒以上），`request_timeout_seconds` 建议不低于 8 秒；超时只会让那两项显示「—」，不影响在线数据。
- `qq_official` 适配器不支持 `context.send_message` 的主动推送（AstrBot 侧限制），自动推送请用 NapCat / `aiocqhttp` 等会话型适配器。
- 插件不缓存反馈正文，也不保存提交人邮箱；推送里只出现昵称、标题、正文与编号。

## 许可

MIT

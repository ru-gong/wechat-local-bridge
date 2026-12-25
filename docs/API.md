# 微信服务 · AI 快速接入说明

> 给其他 AI 看的单文件说明：只读这一份就能正确调用全部能力。服务仅在局域网内自用，不对公网开放。
> 服务版本 2026-11-10.02（北京时间 2026-11-10 更新）。

## 2026-11-10.02 发送人待核规则

发送人未识别时，条目照常返回，`sender_unknown=true`、`uncertain=true`、`sender` 为空，正文和原始顺序保留；服务不会猜测发送人。调用方必须将此条目当作待核观察，不能用来确认供应商答复、数量、日期、交期或签收，也不能据此确认消息身份或跨次读取接续。其他内容仍须按原有条件核验，其他缺失或不确定性不因此放行。

## 0. 快速上手（复制即用）

```bash
BASE=http://<LAN_IP>:8765
KEY=<API_KEY>

# 服务状态（免 key）
curl -s $BASE/health

# 发文字：提交 → 轮询 → 取结果。"收件人名称" 换成真实名称，须与私聊名/群名完全一致
JOB=$(curl -s -X POST $BASE/jobs -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"type":"send_text","to":"收件人名称","text":"你好"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["job_id"])')
while true; do
  R=$(curl -s $BASE/jobs/$JOB -H "X-API-Key: $KEY")
  S=$(echo "$R" | python3 -c 'import sys,json;print(json.load(sys.stdin)["status"])')
  [ "$S" = queued ] || [ "$S" = running ] || break; sleep 10
done
echo "$R"    # status=succeeded 读 result；failed 读 error_code / error

# 上传文件再发送（发图片把 type 换成 send_image）
UP=$(curl -s -X POST $BASE/uploads -H "X-API-Key: $KEY" -F "file=@/path/to/报价单.pdf" | python3 -c 'import sys,json;print(json.load(sys.stdin)["upload_id"])')
curl -s -X POST $BASE/jobs -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d "{\"type\":\"send_file\",\"to\":\"收件人名称\",\"upload_id\":\"$UP\"}"

# 读群（只读；整群约 100 条实测 23–33 分钟）
curl -s -X POST $BASE/jobs -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"type":"read_messages","conversation":"群名称","limit":200,"transcribe_voice":false}'

# 搜公众号文章并附正文
curl -s -X POST $BASE/jobs -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"type":"search_official_accounts","keyword":"人民日报","limit":3,"include_text":true,"text_max_chars":20000}'

# 群里 @ 成员（名称须与群成员显示名完全一致且唯一）
curl -s -X POST $BASE/jobs -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"type":"send_text","to":"群名称","text":"请看一下","mentions":["成员名称"]}'

# 引用回复（sender/text/time_section 原样取自 read_messages 的返回）
curl -s -X POST $BASE/jobs -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"type":"send_text","to":"群名称","text":"收到","quote":{"sender":"成员名称","text":"明天几点开会？"},"mentions":["成员名称"]}'

# 引用回复 + 图片：先发引用文字，再紧接着发图片
curl -s -X POST $BASE/jobs -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d "{\"type\":\"send_image\",\"to\":\"群名称\",\"upload_id\":\"$UP\",\"text\":\"见图\",\"quote\":{\"sender\":\"成员名称\",\"text\":\"有图吗？\"}}"

# 取文章正文
curl -s -X POST $BASE/jobs -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"type":"fetch_article_text","url":"https://mp.weixin.qq.com/s/xxxxxxxx","max_chars":50000}'

# 取消任务（排队中 200；执行中的搜索 202；其它 409）
curl -s -X POST $BASE/jobs/<job_id>/cancel -H "X-API-Key: $KEY"

# 参数越界示例：直接 HTTP 400，不建任务
curl -s -w ' HTTP %{http_code}\n' -X POST $BASE/jobs -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"type":"read_messages","conversation":"收件人名称","limit":201}'
# WebSocket 未读推送：连接后订阅会话名，服务巡检列表未读角标变化并推送（不打开会话）
#   ws://<LAN_IP>:8765/ws?api_key=$KEY
# 发送: {"op":"subscribe","conversations":["<TEST_GROUP>","<TARGET_CONVERSATION>"],"snapshot":true}
# 接收: {"type":"subscribed",...} 然后 {"type":"unread","conversation":"...","unread_count":N,"has_dot":false,"at":false,"visible":true}
# 心跳: {"op":"ping"} -> {"type":"pong"}；也支持协议层 ping/pong。120 秒无任何客户端消息会被断开，请每 30–60 秒 ping 一次；断开后退避重连并重新 subscribe
```

- 所有 `POST /jobs` 立即返回 `202 {"job_id", "status":"queued", "poll"}`；结果都在 `GET /jobs/<job_id>` 的 `result` 中。
- **任务记录持久保存**：服务重启后，已结束的任务仍可用 `GET /jobs/<job_id>` 查询；`GET /jobs` 列出最近 30 个。保留期：最近 90 天、且最多 50000 个，超出的最旧记录会被清除（查询返回 404）。
- **重启时未完成的任务不会被自动重新执行**：重启时仍在排队或执行中的任务会变成 `failed`，错误码 `INTERRUPTED`，并带 `interrupted_while`（`queued` / `running`）。发送类任务另带 `send_state`：`not_sent`（排队中被中断，确定没发，可重新提交）或 `unconfirmed`（执行中被中断，可能已发出，**先 `read_messages` 核对再决定是否重发**）。读取/搜索类任务被中断可直接重新提交。
- 收件人/会话名称必须**完全一致**，否则 `CHAT_NOT_FOUND` 且不做任何操作。
- **表情不参与匹配**：表情符号（emoji，含肤色、组合表情、国旗、数字键帽等）不参与名称比较：比较前会从请求名称和实际名称中同时去掉表情，其余文字（含大小写、空格、标点）仍须完全一致（只与表情相邻的空格一并忽略，如“张三 👊🏻”与“张三👊”一致）；去掉表情后有多个会话/成员一致，或名称只剩表情，则不执行、不发送任何内容。例如 `"to": "项目群😀"` 与群“项目群”一致，`"mentions": ["张三👊"]` 与成员“张三”或“张三🎉”一致。

## 1. 基本信息

- Base URL：`http://<LAN_IP>:8765`
- 鉴权：除 `GET /health` 和 `GET /guide` 外，所有接口都要带请求头
  `X-API-Key: <API_KEY>`
- `GET /guide`：本说明（免 key，markdown）
- `GET /openapi.json`：机器可读接口定义（需 key，字段严格，无额外字段）
- `GET /capabilities`：能力清单、阶段、错误码、典型耗时（需 key）
- `GET /health`：服务状态（免 key）


## 2b. WebSocket 未读摘要推送

连接：`ws://<LAN_IP>:8765/ws`（同端口；也接受路径 `/subscribe`）。

鉴权（任选其一）：
- 查询参数 `?api_key=...`（与 HTTP 的 key 相同）
- 连接后首条消息 `{"op":"auth","api_key":"..."}`
- 或握手时带请求头 `X-API-Key`（部分客户端支持）

客户端 → 服务：

| 消息 | 说明 |
|---|---|
| `{"op":"subscribe","conversations":["名称",...],"snapshot":true/false,"replace":true/false}` | 订阅会话（名称规则与发送/读取相同：完全一致，表情不参与比较）。`snapshot=true` 时尽快推送当前角标；`replace=true` 时用本次列表替换已有订阅 |
| `{"op":"unsubscribe","conversations":["名称",...]}` | 取消订阅 |
| `{"op":"snapshot","conversations":["名称",...]}` | 立即要一份当前角标快照（并并入订阅） |
| `{"op":"ping","t":...}` | 心跳 |

服务 → 客户端：

| 消息 | 说明 |
|---|---|
| `{"type":"hello",...}` | 连接成功 |
| `{"type":"authed","ok":true}` | 首条 auth 成功 |
| `{"type":"subscribed","conversations":[...]}` | 当前订阅列表 |
| `{"type":"unread","conversation":"名称","unread_count":N或null,"has_dot":true/false,"at":true/false,"visible":true/false}` | 某订阅会话的未读角标出现或变化时推送。有数字角标时 `unread_count=N`、`has_dot=false`；只有红点没有数字（如免打扰群、公众号）时 `unread_count=null`、`has_dot=true`，同样表示有未读（2026-10-25.8 起）；无未读为 `unread_count=0`、`has_dot=false`；`at`（2026-10-25.15 起）仅当会话列表该行摘要里实际出现微信自身的「[有人@我]」或「[@所有人]」标记时为 true；消息正文里普通的「@某人」文字不算；标记消失（已读）后下一轮巡检即恢复为 false 并推送变化；`visible=false` 表示本轮巡检未在列表里看到该会话（仅 snapshot 时可能出现） |
| `{"type":"pong","t":...}` | 心跳回复 |
| `{"type":"notice","message":"..."}` | 如巡检因任务占用而推迟 |
| `{"type":"error","error":"...","error_code":...}` | 错误 |

行为要点：
- **只看会话列表上的未读角标**，不会打开任何会话；要读正文请另提 `read_messages` 任务。
- 2026-11-08.03 起后台巡检约每 10 分钟一轮（此前约 30 秒），因此未读推送最多可能延迟约 10 分钟；需要立即知道当前状态时，用 `snapshot:true` 订阅或发送 snapshot，会马上巡检一次。
- 每轮巡检结束后约 30 秒开始下一轮（每轮本身约 40–60 秒）；有任务正在排队或执行时**跳过**该轮，避免抢占。
- 2026-10-25.9 起每轮巡检覆盖整个会话列表（直到列表末尾，或所有订阅会话都已看到且后面没有更多未读），不再限定屏数。每轮有时长上限；达到上限时本轮先推送已看到的结果，并在 /health 的 `unread_monitor.last_error` 中记录（`code":"UNREAD_SCAN_LIMIT"`）。
- 未读从无到有、数字变化、或清零，都会推送（首次观察到 0 且无 @ 时不推，除非 snapshot）。
- 名称匹配规则与第 0 节相同（表情不参与、其余须完全一致；多名命中则报 `CHAT_AMBIGUOUS`，不猜测）。

**连接保活与重连（客户端必须实现）：**
- 服务端在 **120 秒内没有收到客户端任何消息**（JSON 消息或协议层 ping 帧都算）时会直接断开 TCP 连接，**不发送 close 帧**（客户端看到的通常是连接被重置或读到 EOF，而不是带关闭码的正常关闭）。这是固定规则。
- 客户端应每 **30–60 秒** 发送一次 `{"op":"ping","t":<任意值>}`，服务端回 `{"type":"pong","t":<原值>}`；也可以用协议层 ping 帧（服务端回 pong 帧）。
- **订阅不跨连接保留**：订阅只属于当前这条连接，断开即失效。重连后须重新鉴权并重新发送 `subscribe`（建议带 `"snapshot":true` 以补齐断线期间的状态）。
- **只有连接期间才会收到推送**；断线期间的变化不会补发，请依靠重连后的 snapshot。
- 断开后请按退避重连（例如 1s、2s、5s、10s，之后每 30s 重试一次），不要无间隔重试。
- 客户端主动关闭时发送 close 帧，服务端回 close 帧（关闭码 1000）后断开。
- 鉴权失败：收到 `{"type":"error","error_code":"UNAUTHORIZED"}` 后连接即被关闭；未鉴权就发其他操作会收到同样的错误码（连接保留）。

**其他客户端可见行为：**
- 实际推送间隔：每轮巡检本身需要约 40–60 秒，两轮之间再空闲约 30 秒，因此同一变化最迟约 1.5 分钟内推送；有任务排队或执行时该轮跳过，可能更久。
- `subscribe` 带 `snapshot:true` 或发送 `snapshot` 时，如果此刻手机被任务或巡检占用，会先收到 `{"type":"notice","message":"scan deferred; will run when the service is idle"}`，空闲后再推送结果（通常 1 分钟内）。
- `snapshot` 操作会把这些会话**并入当前订阅**；不需要持续关注时请随后发送 `unsubscribe`。
- `snapshot` 结果对每个请求的会话都会推送一条（包括 `unread_count=0`）；之后只在状态（未读数、红点、`at`）变化时推送。
- `visible=false` 仅出现在 snapshot 结果中，表示本轮在会话列表里没有看到该会话（`unread_count=0` 此时不代表"确认无未读"）。
- 名称在列表中命中多个会话时推送 `{"type":"error","error_code":"CHAT_AMBIGUOUS","conversation":"名称"}`，不会猜测。
- `conversations` 必须是非空字符串列表，名称不能只由表情组成，否则返回 `INVALID_REQUEST`；非 JSON 消息返回 `{"type":"error","error":"invalid JSON"}`。
- 维护期间：新的 WebSocket 连接被拒（HTTP 503 MAINTENANCE）；已连接的客户端 `ping` 照常，`subscribe`/`snapshot` 返回 MAINTENANCE 错误，未读推送暂停；维护结束后请重新 `subscribe`（带 snapshot）。
- 服务重启会断开所有连接，按上述规则重连并重新订阅即可。

## 2. 工作方式

所有微信操作都是**异步任务**：

```
POST /jobs            -> 202 {"job_id": "...", "status": "queued", "poll": "/jobs/<id>"}
GET  /jobs/<job_id>   -> 任务详情
GET  /jobs            -> 最近 30 个任务摘要 {id, type, status, created_at, finished_at, error_code}
POST /jobs/<job_id>/cancel -> 取消任务（见下）
```

- 任务在单队列中**串行**执行，排队时间按前面任务累加。建议约 10 秒查询一次，不要并发大量提交。
- `status`：`queued`（排队中，尚未开始）→ `running`（执行中）→ `succeeded` | `failed` | `cancelled`。
- `stage`（与 `progress.stage` 相同）：`queued` → 业务步骤（`sending` / `reading` / `searching` / `fetching`）→ `done` | `failed` | `cancelled`。
- `progress`：排队时含 `queue_position`（在排队任务中的位置）、`jobs_ahead`（前面还有几个任务，含正在执行的）；搜索任务执行中/结束后含 `processed`（已处理候选数 = found + failed）、`found`、`failed`、`total`（请求篇数）。
- 任务对象含 `queue_seconds`（实际排队秒数）与 `run_seconds`（实际执行秒数），仅为实测记录，不代表时效承诺。
- 取消 `POST /jobs/<id>/cancel`：排队中的任务 → 200，直接移出队列，不会执行；执行中的搜索 → 202，在处理下一篇之前停止，已取到的文章保留在 `result` 中，最终 `status=cancelled`、`result.outcome=cancelled`；其它执行中或已结束的任务 → 409（发送类任务一旦开始不能中途取消）。
- 搜索任务较长（每篇约 2–4 分钟），会让后面的任务排队；急需发送/读取时可先取消前面的搜索。
- 成功读 `result`；失败读 `error_code`（见第 5 节）和 `error`（简短说明）。
- 时间均为北京时间（CST）。

任务对象字段：`id, type, params, status, stage, progress{stage, at, ...}, result, error, error_code, retryable?, created_at, started_at, finished_at, queue_seconds, run_seconds`。失败时部分错误码带 `retryable`（true/false）。
`params` 只回显第 3 节列出的输入字段。

## 3. 任务类型（`POST /jobs`，JSON body，`type` 决定类型）

### 3.1 send_text — 发文字
```json
{"type": "send_text", "to": "<ALLOWED_CONVERSATION>", "text": "你好"}
```
| 参数 | 必填 | 类型/范围 | 默认 | 说明 |
|---|---|---|---|---|
| `to` | 是 | 字符串 | — | 收件会话名，须与私聊名/群名完全一致（群名末尾成员数可省略） |
| `text` | 是 | 非空字符串，≤2000 字 | — | 要发送的文字 |
| `mentions` | 否 | 字符串数组，1–10 个，不可重复，每个 ≤64 字 | — | 仅群聊：要 @ 的成员名称（见 3.1.1） |
| `quote` | 否 | 对象 `{sender, text, time_section?}` | — | 引用回复某条已有消息（见 3.1.2），私聊/群聊均可 |

`result`：`{"to": "<ALLOWED_CONVERSATION>", "sent": true, "confirmed": true}`；带 `mentions` 时另含 `mentions`（已 @ 的名称），带 `quote` 时另含 `quoted: true`。

#### 3.1.1 @ 提醒（mentions）
```json
{"type": "send_text", "to": "群名称", "text": "请看一下", "mentions": ["成员A", "成员B"]}
```
- 每个名称必须与群里**恰好一个**成员显示的名称**完全一致**（区分大小写、空格；表情符号不参与比较）；没有该成员、或群里有多个同名成员时，任务失败为 `MEMBER_NOT_FOUND`，**不发送任何内容**。
- 发出的是真正的 @ 提醒（对方会收到“有人@我”），按数组顺序排在文字前面：`@成员A @成员B 请看一下`。
- 只能用于群聊；对私聊使用 `mentions` → `MEMBER_NOT_FOUND`。
- 不支持 @所有人。
- 已知限制：群里有两个及以上成员显示名称相同时，无法 @ 其中任何一个（返回 `MEMBER_NOT_FOUND`）；在自己发出的消息里 @ 文字不会变色，对方那边会收到“有人@我”提醒，这是微信本身的显示方式。
- 耗时：每个被 @ 的成员大约增加 1–2 分钟；带 @ 或引用的一条消息通常需要 3–4 分钟。

#### 3.1.2 引用回复（quote）
```json
{"type": "send_text", "to": "群名称", "text": "收到", "quote": {"sender": "成员A", "text": "明天几点开会？", "time_section": "昨天 11:21"}}
```
| 字段 | 必填 | 说明 |
|---|---|---|
| `quote.sender` | 是 | 被引用消息的发送人，原样取自 `read_messages` 的 `sender`；自己发的填 `me`；私聊里对方发的填对方名称（即会话名） |
| `quote.text` | 是 | 被引用消息的文字，原样取自 `read_messages` 的 `text`，必须**完全一致**（含标点、空格） |
| `quote.time_section` | 否 | 原样取自 `read_messages` 的 `time_section`；同一人发过多条相同文字时用它区分 |

- 在会话最近的消息（大约最新 20–40 条）里查找；必须**恰好一条**消息同时匹配 sender + text（+ time_section），否则失败为 `QUOTE_NOT_FOUND`，**不发送任何内容**。
- 发出后对方看到的是微信原生的引用回复（消息下方带被引用内容）。
- 可与 `mentions` 同时使用：引用回复的文字里带 @。
- 建议流程：先 `read_messages` 拿到目标消息的 `sender` / `text` / `time_section`，再原样填入 `quote`。

### 3.2 send_file / send_image — 发文件 / 图片
先 `POST /uploads`（multipart，字段名 `file`）得到 `upload_id`，再：
```json
{"type": "send_file", "to": "<ALLOWED_CONVERSATION>", "upload_id": "<upload_id>"}
```
| 参数 | 必填 | 类型/范围 | 默认 | 说明 |
|---|---|---|---|---|
| `to` | 是 | 字符串 | — | 收件会话名，精确匹配 |
| `upload_id` | 二选一 | 字符串 | — | `POST /uploads` 返回的 id |
| `local_path` | 二选一 | 字符串 | — | 服务所在机器上的文件路径（一般用 `upload_id`） |
| `text` | 否（用 `mentions`/`quote` 时必填） | 非空字符串，≤2000 字 | — | 先单独发出的一条文字消息，随后紧接着发文件/图片 |
| `mentions` | 否 | 同 3.1 | — | 作用于 `text` 那条文字消息 |
| `quote` | 否 | 同 3.1 | — | 作用于 `text` 那条文字消息 |

`POST /uploads` 返回：`{"upload_id", "filename", "size", "note"?}`。`send_image` 同理。`result`：`{"to", "sent", "confirmed", "filename"}`；带 `text` 时另含 `text_sent`，带 `mentions`/`quote` 时另含 `mentions` / `quoted`。

**引用 + 图片/文件的行为**：微信里图片和文件本身不能作为引用回复发送，也不能带 @。所以 `send_image`/`send_file` 带 `quote` 或 `mentions` 时：
1. 先发一条引用回复（含 @）的文字消息 `text`；
2. 紧接着把图片/文件作为**下一条独立消息**发出（图片本身不显示引用框）。
引用或 @ 校验失败时两条都不发；文字已发出但图片/文件发送失败时，任务为 `failed`，`result` 为 `{"text_sent": true}`，表示文字消息已经发出，不要整条重发。

**收件规则**：发送和读取都只作用于名称**完全一致**的会话（群名末尾的成员数如“(12)”会被忽略；表情符号不参与比较）。找不到 → `CHAT_NOT_FOUND`；有多个同名 → `CHAT_AMBIGUOUS`；进入会话后标题无法确认 → `CHAT_OPEN_FAILED`（`retryable=true`）。均不会发出或读取任何内容。打开会话时标题复核可能多花 7–15 秒；确认进错会话时最多自动重试 1 次，最坏可能多 1–2 分钟。

### 3.3 read_messages — 读聊天记录
```json
{"type": "read_messages", "conversation": "<ALLOWED_CONVERSATION>", "limit": 20, "transcribe_voice": true}
```
| 参数 | 必填 | 类型/范围 | 默认 | 说明 |
|---|---|---|---|---|
| `conversation` | 是 | 字符串 | — | 会话名（私聊名或群名），精确匹配，群名末尾成员数可省略 |
| `limit` | 否 | 整数 1–200 | 20 | 返回的最近真实消息数上限；越界 HTTP 400、不建任务；读到会话开头提前结束 |
| `transcribe_voice` | 否 | 布尔 | true | 是否把较新的语音转成文字 |
| `with_links` | 否 | 布尔 | false | 为聊天里的文章/链接卡片取回真实文章链接。**仅对服务配置中 `links_allowed_conversations` 列出的会话开放**（下文示例用「<ALLOWED_CONVERSATION>」表示其中一个）；对其它任何会话传 `true` → HTTP 400 `INVALID_REQUEST`，不建任务。不传或 `false` 时行为与以前完全相同 |
| `with_article_text` | 否 | 布尔 | false | 打开读取范围内的每张文章卡片，返回文章全文（`articles[]`，见下）。会话限制与 `with_links` 相同：**仅对服务配置中 `links_allowed_conversations` 列出的会话开放**（下文示例用「<ALLOWED_CONVERSATION>」表示其中一个），其它会话传 `true` → HTTP 400 `INVALID_REQUEST`，不建任务。同时会一并取回每篇的链接。不传或 `false` 时行为不变 |
- `result`：
  - `conversation`、`count`（真实消息数，不含时间/系统标记）、`is_group`（是否群聊）、`shared_count`（群里出现“以上为分享的N条聊天记录”时为 N，否则 null）、`reached_start`（是否已读到会话开头）
  - `messages[]`：`{type, sender, text, time_section, shared_history?, sender_unknown?, quote?, unrecognized?, label?, transcribed?, duration_text?, described?, numbers_checked?, numbers_corrected?, uncertain?, uncertain_parts?}`
    - `type`：`text` / `voice` / `image` / `file` / `time` / `system` / `other`（无法归类，通常带 `unrecognized`）
    - `sender`：`me`（自己发的）或对方名称；群聊中为该消息显示的群昵称，无法确定时为空字符串；时间、系统标记为空
    - `time_section`：该消息所属的时间分隔（如 `昨天 11:21`、`周一 16:13`），之前没有分隔时为空
    - `shared_history`：仅当群里有“以上为分享的N条聊天记录”分隔时出现；true 表示属于入群时分享的历史消息，false 表示入群后的消息
    - `unrecognized`：内容无法识别（如表情），`text` 为空
    - 语音：`type=voice`，`text` 为转写文字，`transcribed` 表示是否已转写，`duration_text` 为时长
    - 图片：`type=image`；图中有可读文字时 `text` 为图中文字，否则为图片内容描述（较早的图片可能为空）；`described` 表示是否已做内容描述
    - `sender_unknown`：群聊中无法确定发送人时为 true，此时 `sender` 为空；2026-11-09.11 起同时带 `uncertain=true`，`uncertain_parts` 含 `发送人未识别`。这条消息本身照常返回（正文原样），整次读取不会因此失败；服务不会猜测发送人，请勿据此推断是谁发的
    - 系统提示：`type=system`，`text` 为提示原文（如入群/邀请、撤回、群主变更 `"成员A"已成为新群主`、`成员A@某公司已成为新群主`、`成员A@某公司为企业微信用户，了解更多` 等），`sender` 为空，不计入 `count`；系统提示只说明群的状态变化，不代表任何人的业务回复或确认
    - `quote`：引用回复时被引用的内容（如 `晚风: 可以直接换滤光片吗？`），被引用框不会作为独立消息返回；被引用的是图片等非文字消息时为 `名称: [图片]`（或 `[视频]`、`[文件]` 等）
    - 文件：`type=file`，`text` 为文件名
    - 含数字的文字消息（时间、日期、金额、编号等）会再独立复核一次：`numbers_checked=true` 表示数字已复核一致；`numbers_corrected=true` 表示复核后修正了首次读取的数字；复核不一致时 `uncertain=true`，`uncertain_parts` 列出可能有误的数字段，`text` 保持首次读取结果不做改动。对数字要求严格的场景请以 `uncertain` 为准人工确认。
  - `voice_summary`：`{found, transcribed, not_transcribed}`
  - `date_anchors`（可选，2026-11-09.11 起群聊读取也会提供）：把消息所属的时间分隔换算成公历日期的依据，键为消息在 `messages` 中的位置（字符串，如 `"5"`），只给满足下列条件的文字消息：该消息和它所属的时间分隔在同一次画面采集中都完整可见、发送人已识别、没有任何 `uncertain` 等不确定标记。没有可靠依据的消息不出现在其中（不会推测）。每项：
    - `version`：`physical_section_capture_date_v1`（分隔为 `今天/昨天/前天 HH:MM` 或只有 `HH:MM`）或 `physical_section_capture_date_v2`（分隔为 `M月D日 HH:MM` 或 `YYYY年M月D日 HH:MM`）
    - `job_id`、`message_index`、`message_sha256`（该条消息 `type/sender/text/quote/time_section/shared_history` 的摘要，用于确认锚点与消息一一对应）
    - `date`（`YYYY-MM-DD`，北京时间）、`timezone`（`Asia/Shanghai`）、`section_label`（等于该消息的 `time_section`）、`section_clock`（`HH:MM`）
    - `section_clock_is_exact_message_time`：恒为 false —— 分隔时间是这一段消息开始的时间，不是每条消息的精确发送时间
    - `capture_interval`：`{started_epoch, finished_epoch, small_sha256, full_sha256}`，采集该画面的起止时刻（Unix 秒，间隔 ≤120 秒且不跨午夜）及画面摘要；相对日期（今天/昨天/前天）以采集日为基准换算
    - `year_rule`（仅 v2）：`label_year` = 分隔里写了年份；`capture_year` = 分隔没写年份（聊天界面只对今年的日期省略年份），取采集年份，且换算出的日期不会晚于采集日（否则不给锚点，不会改成别的年份）
    - `physical_source`：该画面与条目的来源摘要（用于审计比对，调用方只需原样保存）
    - `supplier_commitment_inferred`：恒为 false —— 锚点只说明“这条消息属于哪一天的哪个时间段”，不代表任何交期、发货或收货承诺；消息正文里的“明天”“本周五”等需由调用方结合 `date` 自行解读
    - 星期分隔（如 `周一 16:13`）、上午/下午写法的分隔、跨午夜采集等情况不给锚点
  - 仅 `with_links=true` 时出现（2026-10-26.17 起）：
    - 文章/链接卡片类消息额外带 `url` 和 `link_status`：`link_status="ok"` 时 `url` 为确认取得的 `https://mp.weixin.qq.com/...` 文章链接；取不到或无法确认时 `url=null`、`link_status="待确认"`（服务不会猜测或拼凑链接）。
    - `links[]`：本次在会话中看到的每张卡片 `{title, account, url, link_status, matched}`；`matched=false` 表示该卡片未能对应到 `messages` 里的某条消息（仍可按 `title` 使用）。
    - `links_complete`：只表示是否已检查完与本次读取范围对应的全部卡片（覆盖是否完整），**不表示每张卡片都取到了链接**；false 时未覆盖到的卡片可能没有出现在 `links` 中。
    - `links_pending`（整数，≥0）：本次结果中仍为 `待确认` 的链接条数。`0` 表示结果中所有链接都已确认取得；大于 0 时请逐条看 `link_status`，`待确认` 的条目 `url=null`，需要人工确认，不要把它当作已取到。
    - 判断某条链接是否可用，以该条自己的 `link_status` 为准（`ok` 才有 `url`）；要判断“全部链接都取到了”，需同时满足 `links_complete=true` 且 `links_pending=0`。
    - 耗时：每张卡片额外约 20–60 秒，建议用较小的 `limit` 定期读取。
  - 仅 `with_article_text=true` 时出现（2026-11-09.10 起）：
    - 文章卡片消息额外带 `card_title`、`card_digest`（有摘要时）、`card_account`（有来源名时）和 `article_status`。
    - `articles[]`：读取范围内每张文章卡片一项，按聊天顺序：
      - `message_index`：对应卡片在 `messages` 中的位置；`conversation`：会话名
      - `sent_time`：卡片在聊天中的发送时间（北京时间 `YYYY-MM-DD HH:MM`，无法确定时为 null）；`sent_time_text`：聊天里显示的时间分隔原文
      - `title`、`account`（公众号名）、`author`（文章未署名时为空）、`publish_time`（文章发布时间，`YYYY-MM-DD HH:MM` 或 `YYYY-MM-DD`，未显示时为空）
      - `url` / `link_status`：同 `with_links`，`ok` 时有确认的文章链接，否则 `url=null`、`link_status="待确认"`
      - `article_key`：由公众号名 + 标题 + 发布时间生成的稳定键，`url` 为空时可用于去重
      - `text`：正文，Markdown 纯文本：段落之间空一行，小标题为 `##` / `###`，列表项为 `- `，表格为 Markdown 表格，图片在原位置写作 `[图]` 或 `[图: 图注]`，视频为 `[视频]`；广告、点赞/留言/分享等区域不包含
      - `char_count`（正文字数，不含 Markdown 标记和图片占位）、`paragraph_count`、`image_count`；`image_texts`：预留，目前恒为 `[]`
      - `article_status`：`ok` = 正文完整读完；`partial` = 读到了正文但有缺失（`complete=false`，看 `status_reason`）；`failed` = 没读到正文（`text` 为空）。`complete` 仅在 `ok` 时为 true；`truncated=true` 表示在正文结束前停止。**`partial` / `failed` 不能当作全文使用**
      - `status_reason`（非 ok 时）：`gap` / `too_long` / `time_limit` / `page_lost` / `card_not_opened` / `not_an_article` / `page_not_ready` / `top_not_reached` / `card_page_mismatch` / `empty` / `card_not_found` / `chat_position_lost` / `unavailable` / `incomplete`
      - `read_seconds`：该篇实际耗时
    - `article_summary`：`{requested, ok, partial, failed}`
    - 耗时：每篇额外约 1.5–3 分钟（长文更久）。建议一次只读少量文章（较小的 `limit`），并为任务留足等待时间（例如 5 篇按 15–20 分钟等待）。文中图片只给图注，不返回图片本身。
    - 只读：不会点赞、在看、留言、关注、分享或转发。

#### 3.3.1 群聊
- 用法与私聊相同：`{"type":"read_messages","conversation":"<TARGET_CONVERSATION>","limit":200,"transcribe_voice":false}`。
- **群名精确匹配**：`conversation` 必须与群名完全一致；群名末尾显示的成员数如“(11)”可省略、会被忽略；没有同名 → `CHAT_NOT_FOUND`；多个同名 → `CHAT_AMBIGUOUS`；进入后标题无法确认 → `CHAT_OPEN_FAILED`（可重试）。发送（`send_text/send_file/send_image` 的 `to`）同样适用此精确匹配规则。
- 读取为只读操作，不会在群里发送内容、点赞、转发、删除或修改设置。
- **多屏对齐**：一次读取可能覆盖多屏。若相邻屏无法无缺口对齐，任务失败并返回 `READ_WINDOW_GAP`（或窗口不完整时的 `READ_EXTRACTION_INCOMPLETE`），**不会返回部分消息**；服务会先自动重截有限次再失败。时间分隔条有无差异、时间文字长短差异不会单独导致失败。
- 群聊特有的返回字段（其余字段同 3.3）：
  - `is_group`：true。
  - `sender`：该条消息上显示的群昵称，原样返回（含表情；纯表情昵称如 `🙈` 也原样返回）；自己发的为 `me`；无法确定时为空且 `sender_unknown=true`。成员修改了群内显示名（例如迁移到企业微信后显示为 `成员A＠某公司`）时，改名前后的消息 `sender` 会不同，服务不会自动合并，请调用方自行对应（显示名里的符号也按原样，如全角 `＠`）。
  - `shared_history` / `shared_count`：被拉入群时，群里会显示“以上为分享的N条聊天记录”——这是邀请人分享给新成员的入群前历史。`shared_count=N`；分隔之前的消息 `shared_history=true`，入群后的消息为 false。没有该分隔时 `shared_count=null` 且不返回 `shared_history`。
  - `reached_start`：true 表示已读到会话可见的最早处。
- **耗时（实测值，不作保证）**：整群约 100 条历史 + limit=200 约 23–33 分钟；期间队列中其它任务需等待。
- **取消**：排队中可 `POST /jobs/<id>/cancel` 取消（200，不会执行）；开始执行后不能中途取消（409）。
- **已知限制**：昵称末尾的表情符号（如 👊）可能识别成相近的其它表情，昵称文字部分不受影响；同一成员的写法在一次返回内是统一的。

### 3.4 search_official_accounts — 搜公众号文章
```json
{"type": "search_official_accounts", "keyword": "人民日报", "limit": 5, "include_text": false}
```
| 参数 | 必填 | 类型/范围 | 默认 | 说明 |
|---|---|---|---|---|
| `keyword` | 是 | 字符串 | — | 搜索关键词 |
| `limit` | 否 | 整数 1–10 | 5 | 需要的文章篇数；越界 HTTP 400 |
| `include_text` | 否 | 布尔 | false | true 时每篇附带正文 `article_text` |
| `text_max_chars` | 否 | 整数 1000–200000 | 20000 | 每篇正文最多字符数；越界 HTTP 400 |
- `result`：`keyword, limit, outcome, count, articles[], failed_count, failures[], text_summary?`
  - `outcome`：`complete`（全部取到）/ `partial`（部分取到）/ `no_results` / `failed` / `cancelled`（被取消，保留已取到的文章）
  - `articles[]`：`{candidate_index, title, account, author?, url, article_text?}`；`count == len(articles)`
    - `account` 为发布文章的公众号名称；`author` 为文章署名作者（文章有署名时才出现，可能与公众号名称相同或不同）
  - `failures[]`：`{candidate_index, title, stage, error_code}`，`failed_count == len(failures)`
    - `stage`：`open`（打开候选）/ `verify`（核对内容）/ `link`（获取链接）
    - `error_code`：`CANDIDATE_OPEN_FAILED`（打不开，已自动重试 1 次）/ `CANDIDATE_MISMATCH`（打开的不是该候选）/ `CANDIDATE_NOT_ARTICLE`（不是公众号文章）/ `CANDIDATE_LINK_FAILED`（取不到链接）/ `CANDIDATE_DUPLICATE`（与已取到的重复）
  - `article_text`：成功为 `{status:"ok", title, account, author?, publish_time, text, text_chars, truncated, original_chars?, image_urls?, image_count?}`，失败为 `{status:"failed", error_code, error}`
  - `text_summary`：`{requested, ok, failed}`（仅 include_text=true）

### 3.5 fetch_article_text — 取公众号文章正文
```json
{"type": "fetch_article_text", "url": "https://mp.weixin.qq.com/s/xxxxxxxx", "max_chars": 50000}
```
| 参数 | 必填 | 类型/范围 | 默认 | 说明 |
|---|---|---|---|---|
| `url` | 是 | `https://mp.weixin.qq.com/s/...` 或 `/s?__biz=&mid=&idx=&sn=` | — | 其它链接提交时 400 `ARTICLE_URL_NOT_ALLOWED` |
| `max_chars` | 否 | 整数 1000–200000 | 50000 | 正文最多字符数；越界 HTTP 400 |
| `title` | 否 | 字符串 | — | 文章标题提示 |
| `account` | 否 | 字符串 | — | 公众号名称提示 |

- `result`：`url, outcome（complete/failed）, title, account, author?, publish_time, digest, source_url, text, text_chars, truncated, original_chars?（仅截断时）, image_urls?, image_count?（仅有图片时）`。不含读者留言与页脚。

## 4. 典型耗时（不含排队）

| 任务 | 典型耗时 |
|---|---|
| send_text | 约 1–2 分钟 |
| send_text 带 quote / mentions | 约 3–6 分钟 |
| send_file / send_image | 约 2–4 分钟（带 text/quote 再加约 3–6 分钟） |
| read_messages（私聊，limit≈5–20） | 约 1–6 分钟（实测 limit=5 约 5–6 分钟；含语音转写更久） |
| read_messages（整群约 100 条历史，limit=200） | 实测约 23–33 分钟 |
| search_official_accounts | 每篇约 2–4 分钟 |
| fetch_article_text | 多数几秒；最长约 15 分钟 |

## 5. 错误码

| error_code | 含义 |
|---|---|
| INVALID_REQUEST | 参数不合法（提交时直接 400 返回，不创建任务、不计入 jobs_total；或上传文件不存在） |
| MEMBER_NOT_FOUND | `mentions` 中某个名称没有与群里恰好一个成员完全一致（不存在或有同名，表情不参与比较），或会话不是群；未发送任何内容 |
| QUOTE_NOT_FOUND | `quote` 在会话最近约 20–40 条消息内没有恰好一条完全匹配的消息；未发送任何内容 |
| CHAT_NOT_FOUND | 没有名称完全一致的会话（表情不参与比较）；未做任何操作 |
| CHAT_AMBIGUOUS | 有多个名称完全一致的会话（表情不参与比较）；未做任何操作 |
| CHAT_OPEN_FAILED | 已进入某个会话，但无法确认标题与目标完全一致；未继续读/发。`retryable=true`，可稍后重试 |
| NOT_SENT | **确定没有发出**。`failed_step` 指出失败环节（open_chat 找会话 / quote 选引用 / mention 选成员 / compose 输入与核对 / send 发送文件图片）；可以修正后重新提交。2026-10-25.8 起，发送文件/图片时如果中途页面不对而中止，或发送后核对确认消息没有出现在会话中，也返回 NOT_SENT |
| SENT_UNCONFIRMED | **已执行发送动作，但未能确认送达**，消息可能已在群里。**不要直接重发**：先用 `read_messages` 读取该会话确认，确实没有再提交 |
| INTERRUPTED | 服务重启时该任务尚未完成，未被重新执行；见 `interrupted_while` 和（发送类）`send_state` |
| SEND_FAILED | 旧版本（2026-10-25.3 之前）任务的错误码，无法区分是否已发出；处理方式同 SENT_UNCONFIRMED |
| READ_FAILED | 暂时无法读取，可稍后重试 |
| READ_WINDOW_GAP | 多屏读取时相邻窗口无法无缺口对齐（已自动有限次重截）；**不返回任何消息**，可稍后重试 |
| READ_EXTRACTION_INCOMPLETE | 请求的消息窗口在自动重截后仍不完整；**不返回任何消息**，可稍后重试 |
| SEARCH_FAILED | 搜索未能完成，可稍后重试 |
| NO_RESULTS | 搜索没有可用文章 |
| ARTICLE_URL_NOT_ALLOWED | 不是公众号文章链接（提交时 400） |
| ARTICLE_FETCH_FAILED | 暂时取不到正文，可稍后重试 |
| ARTICLE_UNAVAILABLE | 文章已删除、受限或链接无效 |
| ARTICLE_EMPTY | 文章没有正文文字 |
| INTERNAL_ERROR | 服务内部错误 |
| MAINTENANCE | 服务维护中，暂不接受新请求（HTTP 503，带 `retry_after` 秒数和 `Retry-After` 头）；稍后重试，未创建任务 |

提交阶段的参数错误直接返回 HTTP 400：`{"error": "...", "error_code": "INVALID_REQUEST" | "ARTICLE_URL_NOT_ALLOWED"}`。

## 6. /health

`{"ok": true, "service": "wechat-service", "time", "service_ready", "wechat_ready", "queue_pending", "jobs_total"}`（`jobs_total` 为当前保存的任务记录数，含重启前的记录，受保留期限制）
`service_ready=false` 时任务会失败，请稍后再试。

2026-10-25.7 起 /health 另含 `service_version` 和 `maintenance`：`{"on": bool, "reason": str|null, "retry_after": int|null, "since": str|null}`。

2026-10-25.9 起 /health 另含 `unread_monitor`：`{"last_scan": {"round_id","at","screens","elapsed_s","complete","conversations_seen","stop_reason"}|null, "last_error": {"code":"UNREAD_SCAN_LIMIT","round_id","at","screens","elapsed_s","conversations_seen"}|null}`。`complete=false` 表示该轮未覆盖完整列表（推送可能不完整）。没有订阅时不巡检，两项为 null。

2026-10-25.10 起 /health 另含 `shadow_eval`（内部质量评估计数：`enabled`、`records`、`compared`、`agree`、`disagree`、`not_compared`），仅供运维参考，不影响任何接口行为和结果。

2026-10-25.14：打开会话时的会话定位提速，接口、参数、返回结构和错误码均不变；同名会话仍会被拒绝，打开后仍核对标题。

2026-10-25.13：引用定位、@成员面板、搜索建议行和附件面板图标几个环节的内部判断提速，接口、参数、返回结构和错误码均不变。

2026-10-25.12：发送消息时 @成员 与引用两个环节的内部判断提速，接口、参数、返回结构和错误码均不变。

2026-10-25.11：内部若干页面状态判断步骤提速，接口、参数、返回结构和错误码均不变；`shadow_eval.enabled` 现为 false，/health 另含 `judge_routing`（内部运维信息，调用方无需关心）。

## 7. 维护模式

维护模式开启时：
- 新的 HTTP 请求（提交任务、上传、`/capabilities` 等）返回 **HTTP 503**：`{"error": "<原因>", "error_code": "MAINTENANCE", "retry_after": <秒>}`，并带 `Retry-After` 头。不会创建任务。
- 仍可用：`GET /health`、`GET /guide`、`GET /jobs`、`GET /jobs/{id}`（查询已有任务）。
- 新的 WebSocket 连接返回 503 MAINTENANCE；已连接的客户端发 `subscribe` / `snapshot` 会收到 `{"type":"error","error_code":"MAINTENANCE","retry_after":N}`；`ping` 照常。维护期间暂停未读推送。
- 已在执行的任务会正常完成；排队中的任务暂缓，维护结束后按顺序执行。
- 例外（2026-10-25.16 起）：服务计划重启前进入的维护期内，开启维护之前已经排队的任务会继续按顺序执行完，然后服务才重启；重启不会中断任何已提交的任务。维护期间新提交的任务仍返回 503。
- 状态在服务重启后保持。

客户端建议：收到 MAINTENANCE 时按 `retry_after` 等待后重试，或轮询 `/health` 直到 `maintenance.on=false`；WebSocket 客户端在维护结束后重新订阅。

管理接口（需 `X-API-Key`）：
```bash
curl -s -H "X-API-Key: $KEY" http://<LAN_IP>:8765/admin/maintenance              # 查询
curl -s -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -X POST http://<LAN_IP>:8765/admin/maintenance \
  -d '{"on": true, "reason": "设备维护", "retry_after": 600}'                            # 开启（reason ≤300 字，retry_after 0–86400 秒）
curl -s -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -X POST http://<LAN_IP>:8765/admin/maintenance -d '{"on": false}'   # 关闭
```

## 2026-11-09.11 变更

- 「<TARGET_CONVERSATION>」改用与其它会话相同的逐字读取方式：企业微信迁移产生的系统提示（群主变更、企业微信用户提示）以 `type=system` 原文返回，表情昵称原样返回，不再因此读取失败。
- 群聊读取中个别消息的发送人无法确定时，该消息照常返回，带 `sender_unknown=true`、`uncertain=true`、`uncertain_parts` 含 `发送人未识别`，不再让整次读取失败，也不会猜测发送人。
- 较宽的系统提示（如两行的入群邀请提示）现在正确返回为 `type=system`（以前个别情况下会被当作发送人未知的文字消息），因此不再计入 `count`。
- 群聊读取结果新增可选 `date_anchors`（见 3.3）：按画面采集时间把时间分隔换算成日期，支持 `今天/昨天/前天 HH:MM`、`HH:MM`、`M月D日 HH:MM`、`YYYY年M月D日 HH:MM` 分隔（后两种为 v2，带 `year_rule`）。
- 引用的是图片等非文字消息时，`quote` 为 `名称: [图片]` 这类写法；图片消息里识别出多行文字时，`text` 按行换行返回。
- 其它请求参数和返回结构不变。

## 2026-11-09.10 变更

- `read_messages` 读取更快、更准：文字、发送人、时间分隔、引用、语音、文件名和文章卡片的标题/摘要/来源都按原文逐字返回；个别无法这样读取的情况会自动沿用原来的读取方式，结果结构不变。
- 文章卡片消息新增 `card_title` / `card_digest` / `card_account`，文件消息新增 `file_size`（均为可选字段）。
- 新增可选参数 `with_article_text`（仅 `links_allowed_conversations` 列出的会话）：返回读取范围内每篇文章的全文（`articles[]`、`article_summary`），每篇带完整性状态。不使用该参数的请求，参数、行为和返回结构均不变。

## 2026-11-08.05 变更

- `read_messages` 多屏读取更稳：相邻两屏中的图片、语音消息即使识别出的附带文字略有差异，也能正确对齐为同一条；被屏幕边缘截断的消息以完整显示的那一屏为准。仍无法可靠对齐时，照旧返回 `READ_WINDOW_GAP`，不返回部分消息。
- 会话中出现「N条新消息」提示时，服务会先回到最新消息再开始读取，不会因此漏读或读取失败。
- 修正了几类本可正常读取、却被误判为 `READ_EXTRACTION_INCOMPLETE` / `READ_WINDOW_GAP` 的情况。
- 调用参数、返回结构和错误码均不变。

## 2026-11-08.03 变更

- WebSocket 未读后台巡检间隔从约 30 秒放宽到约 10 分钟；snapshot 仍立即巡检。其余接口行为不变。

## 2026-11-05.02.47 变更
- 多屏读取对齐更稳：时间分隔条有无、时间文字长短不一致时，只要正文能唯一对齐仍可合并；对不齐时仍返回 `READ_WINDOW_GAP` / `READ_EXTRACTION_INCOMPLETE`，不返回部分消息。
- 错误码表补充 `READ_WINDOW_GAP`、`READ_EXTRACTION_INCOMPLETE`（语义见第 5 节）；调用参数与成功时的返回结构不变。

## 2026-11-01.21 变更
- **冲突标记**：`read_messages` 结果中，若引用框里的文字与被引用的那条消息不一致，两条消息都会带 `quote_conflict=true`、`uncertain=true` 和 `conflict_variants`（每个版本一项：`text`、`source`、`message_index`；`source` 取 `message`=消息正文、`quote`=引用框文字、`recheck`=对同一条消息的独立二次核对）。服务会对带冲突的消息**自动再核实一次**：核实成功时，`text`（或 `quote`）改为核实后的版本，并带 `conflict_resolved=true`、`resolved_by="verified"`；`quote_conflict`/`date_conflict` 和 `conflict_variants` 仍保留，用于说明当初出现过哪些版本；因冲突而加的 `uncertain` 会去掉（其他原因的 `uncertain`，如数字未确认，仍保留）。核实不了（核实失败、超时、把握不足，或核实结果与所有版本都对不上）时，冲突保持原样：不带 `conflict_resolved`，`uncertain=true`，`text` 保持首次读取的内容，服务**不会自行选其中一个版本**，请以 `conflict_variants` 交由人工或业务规则判断。结果带 `conflict_count`（仍未解决的冲突消息数）和 `conflict_resolved_count`（已核实解决的消息数）。
- **日期词复核**：正文含日期词（下周/下下周/周三/明天/后天/5号/10月30日 等）的文字消息带 `date_checked`。二次核对一致为 `true`；不一致时带 `date_conflict=true` 和 `conflict_variants`，并按上条自动核实：核实成功则采用核实版本、`date_checked=true`、`conflict_resolved=true`；核实不了则带 `uncertain=true`、`uncertain_parts`（有出入的日期词）；无法完成核对时 `date_checked=false` 且 `uncertain=true`。
- `uncertain` / `uncertain_parts` 现在也用于日期词和冲突，不再只针对数字；原有字段含义不变，只新增字段。
- **单条消息画面证据**（只读）：`GET /jobs/{id}/messages/{index}/evidence`，`index` 为该消息在 `result.messages` 中的位置（结果里每条消息也带 `index` 与 `evidence_available`）。只返回这条消息自己的气泡（有引用时含其引用框），绝不返回整屏；返回 PNG（`image_base64`，或 `?format=png` 直接取图）和位置 `region{view,x,y,width,height,view_width,view_height,includes_quote}`（`view`：0=最新一屏，1=往上一屏…）。保存期 **30 天**（自任务结束起，见 `result.evidence_until`，北京时间），过期返回 410 `EVIDENCE_EXPIRED`；本版本之前的任务、time/system 条目、始终未完整显示的气泡返回 404 `EVIDENCE_NOT_AVAILABLE`。维护模式下可用。
- 修正引用归属：引用只挂在下方紧跟引用框的那条消息上（此前偶有挂到相邻消息、或漏挂的情况）。
- 耗时：含日期词或引用的读取可能多约 15–25 秒/条（有上限），一般读取增加不超过 1 分钟。

## 2026-10-30.20 变更
- `read_messages`（`with_links=true`）结果新增 `links_pending`（仍为 `待确认` 的链接条数）；原有字段含义不变。文档明确 `links_complete` 只表示卡片是否都已检查、不表示链接全部取到。另提高了取链的成功率与准确性，调用方式不变。

## 2026-10-27.18 变更
- 拆分开会话错误码：`CHAT_NOT_FOUND`（零命中）、`CHAT_AMBIGUOUS`（多名命中）、`CHAT_OPEN_FAILED`（进入会话后标题无法确认，`retryable=true`）。精确同名规则不变。
- 打开会话后若标题与目标不一致，会换路径复核；确认进错时最多自动回列表重试 1 次（只读）。标题复核约多 7–15 秒；含重试最坏可能多 1–2 分钟。
- 失败任务对象在适用时带 `retryable`（true/false），便于调用方决定是否重提。

## 2026-10-26.17 变更
- `read_messages` 新增可选参数 `with_links`（仅对 `links_allowed_conversations` 列出的会话开放，其它会话传 true 返回 400）：为文章/链接卡片返回真实文章链接 `url` 与 `link_status`（`ok` / `待确认`），并附 `links[]`、`links_complete`。不使用该参数的请求，参数、行为和返回结构均不变。

## 2026-10-25.16 变更
- 服务计划重启时，先进入维护模式并等待所有运行中和已排队的任务执行完毕再重启，不再出现因重启产生的 INTERRUPTED；维护期间 /health 的 `maintenance.on=true`，重启完成后自动关闭。接口、参数、返回结构和错误码均不变。

## 2026-10-25.15 变更
- 未读推送 `at` 字段语义收紧（见上表）。
- 每个任务结束（成功、失败、取消）后，以及每轮未读巡检后，手机都会回到微信会话列表顶部待命。
- 服务日志记录 WS 订阅、取消订阅、snapshot（客户端 IP + 会话名）和每条未读推送（conversation、unread_count、has_dot、at、visible）；密钥一律不写入日志。日志超过 20MB 自动轮转，保留 5 份。


## 按消息获取原始图片和文件（2026-11-10.02）

原气泡证据接口保持不变；气泡证据不等于原件。新能力只返回目标消息附件，不返回整屏、相邻消息或其他会话资料，不向任何会话发送消息。

### 入口与流程
1. `POST /jobs/{job_id}/messages/{index}/media`，JSON：`{"conversation":"原任务返回的完整会话名"}`。index 是原任务 result.messages 的 **0 基位置**。源任务必须是成功的 read_messages，目标必须是 image 或 file。只允许 conversation 字段；不能由调用方声明取件已验证。
2. 新请求返回 HTTP 202：`{"media_job_id":"...","status":"queued","poll":"/jobs/..."}`，也可能返回 running。取件沿用读取和发送的同一串行任务队列；不会并发占用资源。
3. `GET /jobs/{job_id}/messages/{index}/media?conversation=完整会话名` 仅查询。尚未申请返回 MEDIA_NOT_REQUESTED；不会隐式取件。queued/running 返回202；成功返回200元数据；失败返回对应错误。也可通过 `/jobs/{media_job_id}` 查询任务状态。
4. 成功后 `GET /jobs/{job_id}/messages/{index}/media/content?conversation=完整会话名` 返回单条附件二进制。Content-Type、Content-Length、X-Content-SHA256 与元数据一致；文件名在 Content-Disposition 中按 UTF-8 编码。

成功元数据：media_job_id、status，以及 reference（job_id、message_index、conversation）、filename、mime_type、byte_size、sha256（64位小写十六进制）、original=true、expires_at（带+08:00）、download；图片另有 width、height；图片filename用于下载命名，不承诺是发送端相机文件名。`/jobs/{media_job_id}.result` 仅含附件业务元数据，不含状态外壳和服务内部资料。

### 调用规则
- 所有入口沿用 X-API-Key，每次查询和下载重新检查源任务访问范围。共享同一有效密钥的调用方之间不提供身份隔离；历史无独立访问范围的任务沿用共享范围。新任务记录其创建时的访问范围，密钥变更后可能返回 MEDIA_FORBIDDEN。
- 完整会话名必须与源任务一致；不得使用简称。消息不能唯一定位，或来源缺少足够定位证据时拒绝，不猜发送人、顺序或附件对应关系。待核、发送人不明或含不确定信息的消息不取件。
- 同一 job_id + index 幂等；成功、失败或中断后重复请求均复用原终态，不重复打开会话或生成附件。源消息引用变化则拒绝复用。失败后不要反复补读群消息试图规避核验。
- 只接受能确认来自本次取件的单一附件。原件不可得、过期、只剩缩略图、内容不符或无法核验，都不返回替代附件。低于可验证清晰度的图片不保证包含可读单号；调用方应自行人工核对，不能猜读。
- 文件名必须能完整核对；名称截断时，只有完整名称与已显示前后缀唯一对应才继续，否则拒绝。大小按消息所显示的精度核对；缺少大小证据时不宣称核对成功。
- 成功结果自取件完成起保留可下载资格30天，expires_at后返回410。每次返回前核对字节数及摘要；旧文件冲突时拒绝，不覆盖用户既有资料。
- 维护时不接受新的取件；既有任务查询及有效缓存下载保持可用。重启中断不自动重放取件；不会影响既有读取与发送的队列规则。

### 全部错误码

|HTTP|error_code|含义|
|---|---|---|
|400|INVALID_REQUEST|参数、会话字段或请求格式不合法|
|401|UNAUTHORIZED|缺少或错误的鉴权|
|403|MEDIA_FORBIDDEN|无源任务访问权限|
|404|JOB_NOT_FOUND|源任务不存在|
|404|MEDIA_WRONG_INDEX|消息索引不存在或不合法|
|409|MEDIA_WRONG_CONVERSATION|完整会话名与源任务不符|
|409|MEDIA_JOB_NOT_READY|源任务不是成功读取任务|
|415|MEDIA_UNSUPPORTED_TYPE|不是图片或文件消息|
|404|MEDIA_NOT_REQUESTED|尚未申请取件|
|404|MEDIA_NOT_RETAINED|原件未保留，或只有不足以作为原件的图片|
|410|MEDIA_EXPIRED|明确提示原件过期，或下载资格已到期|
|409|MEDIA_NOT_UNIQUELY_LOCATED|无法唯一定位消息|
|409|MEDIA_REFERENCE_CHANGED|源消息引用已变化|
|409|MEDIA_VERIFICATION_FAILED|附件身份、内容或原件属性未通过核验|
|409|MEDIA_INTEGRITY_FAILED|缓存字节数、摘要或来源范围核验失败|
|409|MEDIA_EXPORT_CONFLICT|取件会与已有资料冲突，拒绝覆盖|
|409|MEDIA_SIZE_MISMATCH|文件字节数与消息所示大小不符|
|409|MEDIA_EXPORT_FAILED|未能确认恰好一份本次新产生的附件|
|409|MEDIA_LOCATOR_UNAVAILABLE|旧任务缺少充分的定位证据|
|409|MEDIA_INTERRUPTED|取件被中断，未自动重试|
|409|MEDIA_CANCELLED|取件已取消|
|503|MEDIA_BACKEND_FAILED|取件暂时不可用，不等于原件已过期|
|503|MAINTENANCE|维护中，不接受新的取件|

错误返回 error_code、error；若已创建取件任务，可能另有 media_job_id、status。任何错误均不返回附件二进制。跟单、承运商轨迹查询、审批与台账更新由调用方自行处理。

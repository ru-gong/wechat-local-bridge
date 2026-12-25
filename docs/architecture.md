# 架构说明（面向开发者）

本文说明系统内部结构。面向调用方的接口契约见 [API.md](API.md)，其中不描述实现方式。

## 1. 总体结构

```
调用方（局域网）
   │  HTTP :8765（X-API-Key）
   │  WS /ws 或 /subscribe
   ▼
macOS 主机
   app.py ── HTTP/WS 入口、任务队列、单 worker、/guide、openapi
     ├─ wechat_ops.py     手机操作核心：导航、打开会话、发送、读取、回到会话列表
     ├─ send_ext.py       @ 成员、引用回复
     ├─ struct_read.py    结构化读取（无障碍视图结构），异常时回退视觉读取
     ├─ read_inventory.py 逐条清单读取（仅配置中列出的群聊）
     ├─ 拼接与锚点模块     screen_overlap / stitch_time_tolerant / content_anchor /
     │                    message_date_anchor / fragment_match / msg_geom / ...
     ├─ chat_links.py     文章卡片链接
     ├─ article_text.py   文章正文
     ├─ message_media.py  按消息获取原始图片和文件
     ├─ ts_route.py       判断点路由（local / TypeSafe）
     ├─ shadow.py         判断记录与统计
     ├─ unread_push.py    WebSocket hub 与未读巡检
     ├─ maint.py          维护模式
     └─ settings.py       从 config.json 和环境变量读取部署配置
   ▼ ADB
专用 Android 手机（1080×2400）上的微信
```

配套进程（launchd）：

| 标签 | 作用 |
|---|---|
| `com.wechat-lan-service.service` | 运行 `app.py` |
| `com.wechat-lan-service.scrcpy` | 常驻 scrcpy 投屏，把手机剪贴板同步到 macOS |
| `com.wechat-lan-service.keepalive` | 每 60 秒检查投屏是否在运行，不在则重新拉起 |
| `com.wechat-lan-service.clipwatcher` | 监视 macOS 剪贴板，记录其中的公众号文章链接 |

## 2. 配置外置

`settings.py` 统一读取部署相关配置：

| 配置 | 来源 | 默认 |
|---|---|---|
| 设备序列号 | 环境变量 `ADB_SERIAL` > `config.json` 的 `adb_serial` | 空：不传 `-s`，使用唯一一台已连接设备 |
| 链接提取允许的会话 | `links_allowed_conversations` | 空列表：全部拒绝 |
| 清单读取的群聊 | `inventory_read_conversations` | 空列表 |
| 严格读取的会话 | `strict_read_conversations` | 空列表 |
| launchd 标签 | `launchd_labels` | `com.wechat-lan-service.*` |
| 运行目录 | `WECHAT_LAN_HOME` > `runtime_home` | `~/adb-wechat` |

会话名单每次调用时重新读取。设备序列号在进程启动时读取一次。

## 3. 任务队列

- `POST /jobs` 把任务写入队列，由单个 worker 串行执行。worker 持有 `PHONE_LOCK`，未读巡检也使用同一把锁。
- 任务记录保存在 `jobs.sqlite3`，保留 90 天、最多 5 万条。
- 服务重启时不会重新执行重启前排队或运行中的任务，这些任务会标记为 `INTERRUPTED`，并带 `interrupted_while`。发送类任务还会带 `send_state`（`not_sent` 或 `unconfirmed`）。
- 每个任务结束后，手机会回到微信会话列表顶部。

## 4. 结构化读取与视觉回退

- 结构化读取（`struct_read.py`）依赖手机上已启用的无障碍服务 `com.xiaomi.aicr/com.google.android.accessibility.selecttospeak.SelectToSpeakService`，通过它获取微信界面的视图结构。读取时依据结构、几何位置、内容描述和文章页自身的 HTML id，不依赖微信混淆后的资源 id。
- `ensure_service` 会检查并在需要时重新写入 `enabled_accessibility_services`。
- 结构化读取遇到任何异常都会抛出 `Unavailable`，调用方随后执行原有的视觉读取路径（截图 + 本机 Qwen 视觉模型）。
- 组件升级可能导致视图结构不再暴露。部署时应锁定该组件版本。

## 5. 多屏拼接与时间锚点

- 读取较长会话时，服务从最新一端开始，逐屏向更早的消息滚动，并把相邻屏幕拼接起来。
- 相邻屏幕通过像素对齐和内容锚点确认重叠。时间分隔条是否出现、时间文字长短不同，本身不会导致拼接失败。
- 屏幕边缘被截断的消息，以完整显示它的那一屏为准。
- 如果自动重新截取后仍无法无缺口地拼接，任务失败并返回 `READ_WINDOW_GAP`；窗口不完整时返回 `READ_EXTRACTION_INCOMPLETE`。不会返回部分消息。
- `message_date_anchor.py` 根据同屏可见的时间分隔，为消息生成 `date_anchors`。
- 发送人无法确定时，消息照常返回，并标记 `sender_unknown=true`、`uncertain=true`，不会猜测发送人。

## 6. 判断点：本机 Qwen 与可选 TypeSafe

- 本机路径：oMLX 提供的 OpenAI 兼容接口 `http://127.0.0.1:8000/v1/chat/completions`，模型 `Qwen4-35B-A3B-oQ4e-mtp`。
- 可选远端路径：TypeSafe `jev-preview`（`https://api.typesafe.ai/v1/systemone`）。密钥来自环境变量 `TYPESAFE_API_KEY` 或 `secrets/typesafe.key`。
- `config.json` 的 `judge_routing` 为每个判断点指定 `"local"` 或 `"ts"`，每次调用时重新读取。未配置的判断点按 `"local"` 处理。开源默认配置把 19 个判断点全部设为 `"local"`。
- 路由为 `"ts"` 时，如果 TypeSafe 超时、出错或置信度不足，该次判断回退到本机 Qwen。两条路径不会同时执行后再比较。

| 判断点 | 用途 |
|---|---|
| `overlay_check` | 判断是否有 @ 选择面板或长按菜单浮层 |
| `member_row` | 定位 @ 成员行 |
| `mention_picker` | 判断 @ 面板并定位搜索框 |
| `quote_target` | 定位要引用的消息 |
| `quote_menu` | 定位引用菜单项 |
| `chat_row` | 在会话列表中定位会话行 |
| `search_row` | 在搜索结果中定位联系人或群聊行 |
| `perm_popup` | 判断相册权限弹窗 |
| `album_page` | 判断相册选择页 |
| `panel_icon` | 定位附件面板图标 |
| `voice_center` | 判断屏幕中心是否落在语音气泡上 |
| `search_page` | 判断搜索输入页 |
| `after_suggest` | 判断提交搜索建议后的页面 |
| `suggest_row` | 定位搜索建议行 |
| `section_cards` | 判断搜索结果是否为分区卡片 |
| `search_tab` | 定位搜索结果分类标签 |
| `article_top` | 判断文章是否在顶部 |
| `article_end` | 判断文章是否到结尾 |
| `conflict_arbiter` | 对同一条消息的冲突读取结果，在该消息自身截图上复核一次 |

部分判断点会返回目标框（0–1000 坐标网格），服务将其换算为 1080×2400 设备坐标后执行点击，例如会话行、@ 成员、引用气泡和菜单、附件图标。

## 7. 语音转写

- `read_messages` 的 `transcribe_voice=true` 时，服务调用 `runtime_home/asr/capture-voice.sh`。
- 该脚本临时停止常驻 scrcpy 和 keepalive，启动一个使用 `playback` 音源并开启 `--audio-dup` 的录制 scrcpy，点击语音气泡播放，录制结束后强制结束录制进程。
- `trim_voice.py` 检测静音并裁剪有效语音段，转换为 16k 单声道。
- `transcribe.py` 用 FunASR 加载 SenseVoiceSmall 在本机转写。
- 无论成功失败，脚本退出时都会恢复常驻 scrcpy 和 keepalive。

## 8. 未读巡检与 WebSocket

- 巡检只读取会话列表上的未读角标，不打开会话。手机被任务占用时跳过本轮。
- 每轮扫描直到列表底部，或直到订阅会话都已覆盖且连续多屏没有变化。达到 `unread_scan_max_screens` 或 `unread_scan_max_seconds` 上限时，在 `/health` 中记录错误。
- WebSocket 客户端应定期发送 ping。订阅不跨连接保留，断线期间的变化不会补发，重连后应使用 `snapshot:true`。

## 9. 维护模式与安全重启

- 维护模式开启后，新的提交类请求和新的 WebSocket 连接返回 503 `MAINTENANCE`；`/health`、`/guide` 和查询任务仍可用。运行中的任务会继续执行完。
- `safe_restart.sh` 是唯一的重启入口：
  1. 开启维护模式，并设置 drain，让已排队的任务继续执行完；
  2. 不设超时地等待，直到没有运行中和排队中的任务；
  3. 关闭 drain，重启前再检查一次；如果此时出现任务，则中止并保持维护模式；
  4. 通过 `launchctl kickstart -k` 重启对应标签的服务，并检查 `/health`；
  5. 关闭维护模式（`--keep-maintenance` 可保持开启）。
- 重启前应先查看 `/jobs`。

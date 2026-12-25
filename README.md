简体中文 | [English](README.en.md)

# wechat-local-bridge · 微信局域网自动化服务

> ## ⚠️ 合规与风险免责声明
>
> - 本项目**仅限在你自己拥有或已获授权的设备上**，用于学习、研究和个人效率用途。
> - 通过自动化方式操作微信**可能违反微信/腾讯的平台服务条款**，并**可能触发账号风控**（包括但不限于功能限制、账号限制或封禁）。
> - 本项目与腾讯及微信没有任何关联，也未获得其认可。请勿用于群发、营销、骚扰或其他违反法律法规或平台规则的用途。
> - **使用本项目产生的一切风险和后果由使用者自行承担。** 作者和贡献者不承担任何责任。

**wechat-local-bridge** 是本项目的名称。下文中的“本项目”“本服务”均指 wechat-local-bridge。

## 目录

- [系统定位](#系统定位)
- [核心能力](#核心能力)
- [硬件与运行环境前置条件](#硬件与运行环境前置条件)
- [快速部署](#快速部署)
- [配置说明](#配置说明configjson)
- [可选：开启 TypeSafe](#可选开启-typesafe)
- [运维与零中断重启](#运维与零中断重启)
- [文档导航](#文档导航)
- [许可证](#许可证)

## 系统定位

wechat-local-bridge 是一个运行在 macOS 主机上的局域网服务。它通过 ADB 驱动一台专用 Android 手机上的微信，对外提供 **HTTP 异步任务接口**和 **WebSocket 未读推送**。局域网内的其他程序或 AI 助手可以提交任务：发送文字、文件和图片（支持群内 @ 和引用回复），读取会话消息（含语音转文字、文章链接和文章全文），搜索公众号文章，获取文章正文，以及订阅会话的未读角标变化。

- **单通道串行队列**：所有任务进入同一个队列，由单个 worker 依次执行，同一时间只占用一部手机。
- **结构化读取优先，视觉读取回退**：读取会话时优先使用手机无障碍组件暴露的界面结构；结构化读取出现异常时，自动回退到截图加本机视觉模型的读取路径。
- **精确名称匹配**：会话名、群名和 @ 成员名在忽略表情符号后，其余字符必须完全一致；没有匹配或匹配到多个时直接报错，不做猜测。
- **本机模型即可运行**：默认配置下，所有判断都由本机 oMLX 上的 Qwen 视觉模型完成；TypeSafe 是可选增强。

## 核心能力

| 能力 | 任务类型 / 入口 |
|---|---|
| 发送文字（可选 @ 成员、引用某条消息） | `send_text` |
| 发送文件 / 图片 | `send_file` / `send_image`（先 `POST /uploads`） |
| 读取会话消息（结构化读取优先，视觉回退） | `read_messages`（可选 `transcribe_voice`、`with_links`、`with_article_text`） |
| 读取文章链接 / 文章全文 | `read_messages` 的 `with_links` / `with_article_text` |
| 语音消息转文字 | `read_messages` 的 `transcribe_voice`（默认开启） |
| 按消息获取原始图片和文件 | `POST /jobs/{job_id}/messages/{index}/media` |
| 搜索公众号文章 | `search_official_accounts` |
| 获取文章正文 | `fetch_article_text` |
| 未读角标推送 | WebSocket `/ws` 或 `/subscribe` |
| 零中断维护重启 | `./safe_restart.sh`（见[运维与零中断重启](#运维与零中断重启)） |

## 硬件与运行环境前置条件

- **主机**：一台 macOS 电脑（开发环境为 Apple Silicon Mac），与调用方处于同一局域网。
- **Python 3.11 或 3.12**：服务本身只使用 Python 标准库（开发环境为 3.11）。上传解析使用标准库 `cgi`，该模块已在 **Python 3.13 中移除**，因此不要使用 3.13 及以上版本。Pillow 只是 TypeSafe 路径缩放小图时的备用方案，macOS 自带的 `sips` 可用时不需要安装。
- **专用 Android 手机**：一台专门用于本服务的小米手机，屏幕分辨率 **1080×2400**，通过 USB 连接主机并开启 USB 调试。代码中的坐标和几何判断按这个分辨率编写。
- **微信**：手机上登录一个专用微信账号。
- **ADBKeyboard**：安装 ADBKeyboard 并作为输入法使用，用于输入中文。请保持使用 ADBKeyboard。
- **scrcpy**：主机安装 scrcpy。常驻投屏会把手机剪贴板同步到 macOS 剪贴板，文章链接的获取依赖这一点；录制语音时会临时改用可录音的 scrcpy 实例。
- **Android platform-tools（adb）**。
- **无障碍组件（结构化读取）**：结构化读取依赖小米系统预装的「小米澎湃AI引擎」（`com.xiaomi.aicr`）中的随选朗读式无障碍服务（`com.google.android.accessibility.selecttospeak.SelectToSpeakService`）。请注意：
  - 该组件升级后，微信界面结构可能不再对外暴露，结构化读取会失败并回退到视觉读取，或者读取失败。建议**锁定该组件版本**：关闭应用商店的自动升级，并把该应用加入商店的忽略更新名单。
  - 结构化读取不可用时，服务会自动回退到视觉读取路径。
- **本机视觉模型**：在主机上运行 [oMLX](https://github.com/jundot/omlx)，并加载 Qwen 视觉模型（开发环境使用 `Qwen4-35B-A3B-oQ4e-mtp`），监听 `http://127.0.0.1:8000/v1/chat/completions`。oMLX 的访问密钥从 `~/.omlx/settings.json` 读取。
- **语音转写**：在 `~/adb-wechat/asr/` 建立 Python 虚拟环境，安装 FunASR 及其依赖（`funasr`、`soundfile`、`numpy`、`scipy`，可选 `librosa`），并把 **SenseVoiceSmall** 模型放到 `~/adb-wechat/asr/model/SenseVoiceSmall/`。

## 快速部署

以下假设把项目放在 `~/adb-wechat/service/`，辅助脚本放在 `~/adb-wechat/bin/`，语音脚本放在 `~/adb-wechat/asr/`。

```bash
# 获取源码（仓库位于 GitHub 账号 ru-gong 下）
git clone https://github.com/ru-gong/wechat-local-bridge.git
cd wechat-local-bridge

mkdir -p ~/adb-wechat/{service,bin,asr,logs,captured}
# 把仓库根目录的 *.py、*.sh、openapi.json、AI_GUIDE.md、config.example.json 复制到 ~/adb-wechat/service/
cp runtime/bin/*.sh ~/adb-wechat/bin/
cp runtime/asr/* ~/adb-wechat/asr/
chmod +x ~/adb-wechat/bin/*.sh ~/adb-wechat/asr/*.sh ~/adb-wechat/service/safe_restart.sh

cd ~/adb-wechat/service
cp config.example.json config.json
# 编辑 config.json：把 api_key 改成你自己的随机密钥；如有多台设备，填写 adb_serial
```

`runtime/` 目录内容：

| 路径 | 作用 |
|---|---|
| `runtime/bin/clip-watcher.sh` | 监视 macOS 剪贴板，记录其中的公众号文章链接 |
| `runtime/bin/keepalive.sh` | 定期检查常驻 scrcpy 是否在运行，不在则重新拉起 |
| `runtime/bin/type-text.sh` | 通过 ADBKeyboard 输入中文（不按发送） |
| `runtime/bin/scrcpy-launch.sh` | 启动常驻 scrcpy，按配置决定是否指定设备序列号 |
| `runtime/asr/` | 语音截录与转写：`capture-voice.sh`、`transcribe.sh`、`transcribe.py`、`trim_voice.py` |
| `runtime/launchd/*.plist.example` | 4 个 launchd 模板：`service`、`scrcpy`、`keepalive`、`clipwatcher` |

然后安装 launchd 模板：

```bash
cd runtime/launchd
for f in *.plist.example; do
  out=~/Library/LaunchAgents/${f%.example}
  sed "s#/Users/&lt;YOUR_USER&gt;#$HOME#g" "$f" > "$out"
done
for l in service scrcpy keepalive clipwatcher; do
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.wechat-lan-service.$l.plist
done
```

> 注意：上面 `sed` 中的 `&lt;` 和 `&gt;` 是 plist 文件里对 `<` 和 `>` 的 XML 转义写法。执行后请确认生成的 plist 中已经没有 `YOUR_USER`。

检查服务：

```bash
curl -s http://127.0.0.1:8765/health
```

## 配置说明（config.json）

部署相关配置集中由 `settings.py` 从 `config.json` 和环境变量读取。会话名单每次调用时重新读取，修改后无需重启；设备序列号在进程启动时读取一次，修改后需要重启服务。

| 配置项 | 默认 | 说明 |
|---|---|---|
| `api_key` | `CHANGE_ME` | 调用方使用的 API Key，请改成随机值，不要提交到仓库 |
| `host` / `port` | `0.0.0.0` / `8765` | 监听地址和端口 |
| `adb_serial` | `""` | 专用手机的 ADB 序列号。留空时使用唯一一台已连接的设备。环境变量 `ADB_SERIAL` 优先 |
| `runtime_home` | `~/adb-wechat` | 辅助脚本（`bin/`）、语音脚本（`asr/`）和链接日志（`captured/`）所在目录。环境变量 `WECHAT_LAN_HOME` 优先。可选覆盖项：`voice_capture_script`、`type_text_script`、`links_log` |
| `launchd_labels` | `com.wechat-lan-service.*` | launchd 标签。`safe_restart.sh` 读取 `service`，服务健康检查读取 `scrcpy` |
| `links_allowed_conversations` | `[]` | 允许 `read_messages` 使用 `with_links` / `with_article_text` 的会话名（精确匹配）。为空时，所有会话都会拒绝这两个参数 |
| `inventory_read_conversations` | `[]` | 使用逐条清单读取方式的群聊名称（精确匹配）。为空时，所有会话使用默认读取方式 |
| `strict_read_conversations` | `[]` | 使用严格读取约定的会话名（精确匹配）。为空时，没有会话使用严格读取约定 |
| `test_conversation` | `"<TEST_GROUP>"` | 仅作说明：你预留的发送测试会话。服务不读取此项 |
| `whitelist` | `[]` | 已弃用，不再作为发送限制；发送以会话标题精确匹配为准 |
| `unread_scan_max_screens` / `unread_scan_max_seconds` | `20` / `180` | 未读巡检单轮上限 |
| `shadow_eval` / `shadow_timeout_s` | `false` / `3` | 影子评估开关与超时（秒） |
| `judge_timeout_s` | `3` | 判断请求超时（秒） |
| `judge_routing` | 全部 `"local"` | 19 个判断点各自使用 `"local"` 或 `"ts"` |

默认配置下，所有判断点都使用本机 oMLX 上的 Qwen 视觉模型，因此只配置本机模型即可运行。

## 可选：开启 TypeSafe

[TypeSafe](https://api.typesafe.ai) 的 `jev-preview` 可以作为判断点的可选增强，用于页面状态判断、冲突结果复核，以及辅助点击：部分判断点会返回目标框，服务再把目标框换算成点击坐标（例如会话行、@ 成员、引用气泡与菜单、附件图标）。

`config.example.json` 中 19 个判断点默认全部为 `"local"`。按需开启：

1. 把 TypeSafe API Key 写入环境变量 `TYPESAFE_API_KEY`，或写入 `secrets/typesafe.key`（权限设为 600）。不要把密钥提交到仓库。
2. 在 `config.json` 的 `judge_routing` 中，把需要的判断点改为 `"ts"`。`judge_routing` 每次调用时都会重新读取，修改后无需重启。未配置的判断点按 `"local"` 处理。
3. 路由为 `"ts"` 的判断点，如果 TypeSafe 超时、出错或置信度不足，该次判断会自动回退到本机 Qwen。

19 个判断点：`overlay_check`、`search_page`、`after_suggest`、`voice_center`、`article_top`、`article_end`、`perm_popup`、`album_page`、`section_cards`、`member_row`、`quote_menu`、`chat_row`、`quote_target`、`mention_picker`、`suggest_row`、`panel_icon`、`search_tab`、`search_row`、`conflict_arbiter`。

## 运维与零中断重启

- 部署或重启前先查看 `GET /jobs`，确认没有运行中或排队中的任务。
- 重启只能使用 `./safe_restart.sh [--reason 文本] [--keep-maintenance] [--poll 秒]`。它会先开启维护模式（新请求返回 503），让已排队的任务继续执行完，然后不设超时地等待，直到没有运行中和排队中的任务；重启前再检查一次，通过 launchd 重启，检查 `/health`，最后关闭维护模式。因此计划内重启不会打断任务。不要直接 kill 服务进程。
- 退出码：0 成功；3 重启前出现了新任务，已中止且维护模式保持开启；4 `/health` 检查失败，维护模式保持开启。
- 测试发送只发到你自己预留的测试会话，并在内容中加入明确的测试标记。

## 文档导航

| 文档 | 读者 | 内容 |
|---|---|---|
| [docs/architecture.md](docs/architecture.md) | 开发者 | 架构、结构化读取与视觉回退、多屏拼接与时间锚点、判断点路由、语音转写、串行队列与安全重启 |
| [docs/API.md](docs/API.md) | 调用方 | 接口契约、参数、错误码和调用约定；服务启动后也可通过 `GET /guide` 在线查看 |
| [runtime/README.md](runtime/README.md) | 部署者 | 辅助脚本与 launchd 模板说明 |
| [LICENSE](LICENSE) | 所有人 | Apache License 2.0 全文 |

## 许可证

本项目基于 [Apache License 2.0](LICENSE) 发布。

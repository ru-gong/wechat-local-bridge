[简体中文](README.md) | English

# wechat-local-bridge · WeChat LAN Automation Service

> ## ⚠️ Compliance & Risk Disclaimer
>
> - This project is intended **only for devices you own or are authorized to use**, for learning, research, and personal productivity.
> - Operating WeChat through automation **may violate the WeChat/Tencent platform terms of service** and **may trigger account risk controls** (including but not limited to feature restrictions, account restrictions, or bans).
> - This project is not affiliated with or endorsed by Tencent or WeChat. Do not use it for bulk messaging, marketing, harassment, or any other purpose that violates laws, regulations, or platform rules.
> - **You assume all risks and consequences arising from the use of this project.** The authors and contributors accept no liability.

**wechat-local-bridge** is the name of this project. "This project" and "this service" below both refer to wechat-local-bridge.

## Contents

- [Overview](#overview)
- [Core Capabilities](#core-capabilities)
- [Hardware and Runtime Prerequisites](#hardware-and-runtime-prerequisites)
- [Quick Deployment](#quick-deployment)
- [Configuration](#configuration-configjson)
- [Optional: Enabling TypeSafe](#optional-enabling-typesafe)
- [Operations and Zero-Interruption Restarts](#operations-and-zero-interruption-restarts)
- [Documentation](#documentation)
- [License](#license)

## Overview

wechat-local-bridge is a LAN service that runs on a macOS host. It drives WeChat on a dedicated Android phone over ADB and exposes an **asynchronous HTTP job API** and **WebSocket unread notifications**. Other programs or AI assistants on the LAN can submit jobs to send text, files, and images (including @mentions and quoted replies in groups); read conversation messages (including voice transcription, article links, and full article text); search official-account articles; fetch article text; and subscribe to changes in conversation unread badges.

- **Single-channel serial queue**: All jobs enter one queue and are executed one at a time by a single worker, so only one phone is used at any moment.
- **Structured reading first, visual fallback**: When reading a conversation, the service first uses the UI structure exposed by the phone's accessibility component. If structured reading fails, it automatically falls back to reading from screenshots with the local vision model.
- **Exact name matching**: For conversation names, group names, and @mention member names, every character other than emoji must match exactly. If nothing matches, or more than one candidate matches, the service returns an error instead of guessing.
- **Runs with a local model only**: In the default configuration, every judgment is made by the Qwen vision model served locally by oMLX. TypeSafe is an optional enhancement.

## Core Capabilities

| Capability | Job type / endpoint |
|---|---|
| Send text (optionally @mention members or quote a message) | `send_text` |
| Send a file / image | `send_file` / `send_image` (upload first with `POST /uploads`) |
| Read conversation messages (structured reading first, visual fallback) | `read_messages` (optional `transcribe_voice`, `with_links`, `with_article_text`) |
| Retrieve article links / full article text | `with_links` / `with_article_text` of `read_messages` |
| Transcribe voice messages | `transcribe_voice` of `read_messages` (enabled by default) |
| Retrieve the original image or file of a message | `POST /jobs/{job_id}/messages/{index}/media` |
| Search official-account articles | `search_official_accounts` |
| Fetch article text | `fetch_article_text` |
| Unread badge notifications | WebSocket `/ws` or `/subscribe` |
| Zero-interruption maintenance restart | `./safe_restart.sh` (see [Operations and Zero-Interruption Restarts](#operations-and-zero-interruption-restarts)) |

## Hardware and Runtime Prerequisites

- **Host**: A macOS computer (the development environment is an Apple Silicon Mac) on the same LAN as the callers.
- **Python 3.11 or 3.12**: The service itself uses only the Python standard library (the development environment uses 3.11). Upload parsing uses the standard-library `cgi` module, which was **removed in Python 3.13**, so do not use Python 3.13 or later. Pillow is only a fallback for scaling small images on the TypeSafe path and is not needed when the macOS `sips` tool is available.
- **Dedicated Android phone**: A Xiaomi phone dedicated to this service, with a screen resolution of **1080×2400**, connected to the host over USB with USB debugging enabled. Coordinates and geometry checks in the code are written for this resolution.
- **WeChat**: A dedicated WeChat account signed in on the phone.
- **ADBKeyboard**: Install ADBKeyboard and use it as the input method for entering Chinese text. Keep using ADBKeyboard.
- **scrcpy**: Install scrcpy on the host. The resident mirroring session syncs the phone clipboard to the macOS clipboard, which article-link retrieval relies on. Voice recording temporarily uses a separate scrcpy instance that can capture audio.
- **Android platform-tools (adb)**.
- **Accessibility component (structured reading)**: Structured reading depends on the Select-to-Speak-style accessibility service (`com.google.android.accessibility.selecttospeak.SelectToSpeakService`) in Xiaomi HyperAI Engine (小米澎湃AI引擎, `com.xiaomi.aicr`), which is preinstalled on Xiaomi systems. Note:
  - After this component is updated, the WeChat UI structure may no longer be exposed. Structured reading may then fail and fall back to visual reading, or the read may fail. It is recommended to **pin the component version**: turn off automatic updates in the app store and add the app to the store's update ignore list.
  - When structured reading is unavailable, the service automatically falls back to the visual reading path.
- **Local vision model**: Run [oMLX](https://github.com/jundot/omlx) on the host with a Qwen vision model loaded (the development environment uses `Qwen4-35B-A3B-oQ4e-mtp`), listening on `http://127.0.0.1:8000/v1/chat/completions`. The oMLX access key is read from `~/.omlx/settings.json`.
- **Voice transcription**: Create a Python virtual environment in `~/adb-wechat/asr/`, install FunASR and its dependencies (`funasr`, `soundfile`, `numpy`, `scipy`, and optionally `librosa`), and place the **SenseVoiceSmall** model in `~/adb-wechat/asr/model/SenseVoiceSmall/`.

## Quick Deployment

The steps below assume the project is placed in `~/adb-wechat/service/`, helper scripts in `~/adb-wechat/bin/`, and voice scripts in `~/adb-wechat/asr/`.

```bash
# Get the source (the repository is hosted under the GitHub account ru-gong)
git clone https://github.com/ru-gong/wechat-local-bridge.git
cd wechat-local-bridge

mkdir -p ~/adb-wechat/{service,bin,asr,logs,captured}
# Copy *.py, *.sh, openapi.json, AI_GUIDE.md and config.example.json from the repository root to ~/adb-wechat/service/
cp runtime/bin/*.sh ~/adb-wechat/bin/
cp runtime/asr/* ~/adb-wechat/asr/
chmod +x ~/adb-wechat/bin/*.sh ~/adb-wechat/asr/*.sh ~/adb-wechat/service/safe_restart.sh

cd ~/adb-wechat/service
cp config.example.json config.json
# Edit config.json: replace api_key with your own random key; set adb_serial if more than one device is connected
```

Contents of the `runtime/` directory:

| Path | Purpose |
|---|---|
| `runtime/bin/clip-watcher.sh` | Watches the macOS clipboard and records official-account article links found in it |
| `runtime/bin/keepalive.sh` | Periodically checks that the resident scrcpy is running and relaunches it if not |
| `runtime/bin/type-text.sh` | Types Chinese text through ADBKeyboard (does not press Send) |
| `runtime/bin/scrcpy-launch.sh` | Starts the resident scrcpy, passing the device serial only when one is configured |
| `runtime/asr/` | Voice capture and transcription: `capture-voice.sh`, `transcribe.sh`, `transcribe.py`, `trim_voice.py` |
| `runtime/launchd/*.plist.example` | 4 launchd templates: `service`, `scrcpy`, `keepalive`, `clipwatcher` |

Then install the launchd templates:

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

> Note: `&lt;` and `&gt;` in the `sed` command above are the XML-escaped forms of `<` and `>` used in the plist files. After running it, make sure the generated plist files no longer contain `YOUR_USER`.

Check the service:

```bash
curl -s http://127.0.0.1:8765/health
```

## Configuration (config.json)

Deployment settings are read centrally by `settings.py` from `config.json` and environment variables. Conversation lists are re-read on every call, so changes take effect without a restart. The device serial is read once when the process starts, so changing it requires a service restart.

| Key | Default | Description |
|---|---|---|
| `api_key` | `CHANGE_ME` | API key used by callers. Replace it with a random value and never commit it |
| `host` / `port` | `0.0.0.0` / `8765` | Listen address and port |
| `adb_serial` | `""` | ADB serial of the dedicated phone. When empty, the only connected device is used. The `ADB_SERIAL` environment variable takes precedence |
| `runtime_home` | `~/adb-wechat` | Directory containing helper scripts (`bin/`), voice scripts (`asr/`), and the link log (`captured/`). The `WECHAT_LAN_HOME` environment variable takes precedence. Optional overrides: `voice_capture_script`, `type_text_script`, `links_log` |
| `launchd_labels` | `com.wechat-lan-service.*` | launchd labels. `safe_restart.sh` reads `service`; the service health check reads `scrcpy` |
| `links_allowed_conversations` | `[]` | Exact names of conversations for which `read_messages` accepts `with_links` / `with_article_text`. When empty, both options are refused for every conversation |
| `inventory_read_conversations` | `[]` | Exact names of group conversations read with the per-message inventory reader. When empty, every conversation uses the default reader |
| `strict_read_conversations` | `[]` | Exact names of conversations read with the strict read contract. When empty, no conversation uses the strict read contract |
| `test_conversation` | `"<TEST_GROUP>"` | Documentation only: the conversation you reserve for send tests. The service does not read this key |
| `whitelist` | `[]` | Deprecated and no longer used as a send restriction; sends rely on exact conversation-title matching |
| `unread_scan_max_screens` / `unread_scan_max_seconds` | `20` / `180` | Per-round limits for the unread scan |
| `shadow_eval` / `shadow_timeout_s` | `false` / `3` | Shadow evaluation switch and timeout (seconds) |
| `judge_timeout_s` | `3` | Judgment request timeout (seconds) |
| `judge_routing` | All `"local"` | Each of the 19 judgment points uses `"local"` or `"ts"` |

With the default configuration, every judgment point uses the Qwen vision model served locally by oMLX, so configuring the local model alone is enough to run the service.

## Optional: Enabling TypeSafe

`jev-preview` from [TypeSafe](https://api.typesafe.ai) can optionally enhance judgment points: page-state checks, review of conflicting read results, and assisted tapping. Some judgment points return a target box, which the service converts into tap coordinates (for example, conversation rows, @mention members, quoted bubbles and their menu, and attachment icons).

In `config.example.json`, all 19 judgment points default to `"local"`. To enable TypeSafe where needed:

1. Put your TypeSafe API key in the `TYPESAFE_API_KEY` environment variable, or in `secrets/typesafe.key` (set permissions to 600). Never commit the key.
2. In `judge_routing` in `config.json`, set the judgment points you want to `"ts"`. `judge_routing` is re-read on every call, so no restart is needed. Judgment points that are not configured are treated as `"local"`.
3. For a judgment point routed to `"ts"`, if TypeSafe times out, returns an error, or returns a low-confidence answer, that judgment automatically falls back to the local Qwen model.

The 19 judgment points are: `overlay_check`, `search_page`, `after_suggest`, `voice_center`, `article_top`, `article_end`, `perm_popup`, `album_page`, `section_cards`, `member_row`, `quote_menu`, `chat_row`, `quote_target`, `mention_picker`, `suggest_row`, `panel_icon`, `search_tab`, `search_row`, `conflict_arbiter`.

## Operations and Zero-Interruption Restarts

- Before deploying or restarting, check `GET /jobs` and make sure no job is running or queued.
- Restart only with `./safe_restart.sh [--reason TEXT] [--keep-maintenance] [--poll SEC]`. It first turns on maintenance mode (new requests receive 503) and lets already queued jobs finish. It then waits, with no time limit, until nothing is running or queued, checks once more right before the restart, restarts the service through launchd, checks `/health`, and finally turns maintenance mode off. A planned restart therefore does not interrupt jobs. Do not kill the service process directly.
- Exit codes: 0 success; 3 a new job appeared before the restart, so the restart was aborted and maintenance mode stays on; 4 the `/health` check failed and maintenance mode stays on.
- Send test messages only to a test conversation you reserve yourself, and include a clear test marker in the content.

## Documentation

| Document | Audience | Contents |
|---|---|---|
| [docs/architecture.md](docs/architecture.md) | Developers | Architecture, structured reading and visual fallback, multi-screen stitching and time anchors, judgment-point routing, voice transcription, serial queue and safe restart |
| [docs/API.md](docs/API.md) | Callers | API contract, parameters, error codes, and calling conventions; also available online at `GET /guide` once the service is running |
| [runtime/README.md](runtime/README.md) | Deployers | Helper scripts and launchd templates |
| [LICENSE](LICENSE) | Everyone | Full text of the Apache License 2.0 |

## License

This project is licensed under the [Apache License 2.0](LICENSE).

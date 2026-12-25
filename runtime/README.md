# 运行配套模板

这些文件是运行配套脚本和 launchd 模板。示例安装位置：

- 服务源码：`~/adb-wechat/service/`
- 辅助脚本：`~/adb-wechat/bin/`（`clip-watcher.sh`、`keepalive.sh`、`type-text.sh`、`scrcpy-launch.sh`）
- 语音脚本：`~/adb-wechat/asr/`（`capture-voice.sh`、`transcribe.sh`、`transcribe.py`、`trim_voice.py`）
- launchd：`~/Library/LaunchAgents/com.wechat-lan-service.*.plist`

## launchd 模板

| 模板 | 作用 |
|---|---|
| `launchd/com.wechat-lan-service.service.plist.example` | 启动 `service/app.py`（HTTP/WS :8765） |
| `launchd/com.wechat-lan-service.scrcpy.plist.example` | 通过 `bin/scrcpy-launch.sh` 常驻投屏 |
| `launchd/com.wechat-lan-service.keepalive.plist.example` | 定期检查投屏是否在运行 |
| `launchd/com.wechat-lan-service.clipwatcher.plist.example` | 监视剪贴板中的文章链接 |

安装前，把模板中的 `/Users/<YOUR_USER>` 替换为实际主目录，去掉文件名末尾的 `.example`，再复制到 `~/Library/LaunchAgents/`。plist 中的尖括号以 XML 转义形式保存。

## 设备序列号

脚本按以下顺序确定设备：环境变量 `ADB_SERIAL`，然后 `service/config.json` 的 `adb_serial`。两者都为空时，不传 `-s`，此时应只连接一台设备。

## 重启

只能通过 `safe_restart.sh` 重启服务。重启前先查看 `/jobs`，不要打断进行中的任务。

## 密钥与配置

`config.json` 和 `secrets/` 不应提交。参考仓库根目录的 `config.example.json`。

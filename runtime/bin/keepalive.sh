#!/bin/bash
# Monitor only: scrcpy itself is supervised by launchd (com.wechat-lan-service.scrcpy, KeepAlive).
# If it is somehow not running, kickstart that service. Do NOT nohup scrcpy here:
# a process nohup'd from a short-lived launchd interval job dies with its job.
export PATH="$HOME/bin:$HOME/tools/platform-tools:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
BASE="${WECHAT_LAN_HOME:-$HOME/adb-wechat}"
CFG="$BASE/service/config.json"
# Device serial: $ADB_SERIAL, else config.json "adb_serial", else empty (adb uses the only connected device).
SERIAL="${ADB_SERIAL:-}"
if [ -z "$SERIAL" ] && [ -f "$CFG" ]; then
  SERIAL="$(python3 -c "import json,sys;print(json.load(open(sys.argv[1])).get('adb_serial','') or '')" "$CFG" 2>/dev/null)"
fi
SCRCPY_LABEL="${SCRCPY_LAUNCHD_LABEL:-com.wechat-lan-service.scrcpy}"
ADB_SEL=()
[ -n "$SERIAL" ] && ADB_SEL=(-s "$SERIAL")
LOG="$BASE/logs/keepalive.log"
mkdir -p "$BASE/logs" "$BASE/captured"
ts(){ date '+%Y-%m-%d %H:%M:%S %Z'; }
ADB_BIN="$HOME/bin/adb"; [ -x "$ADB_BIN" ] || ADB_BIN="$(command -v adb)"
state="$("$ADB_BIN" ${ADB_SEL[@]+"${ADB_SEL[@]}"} get-state 2>/dev/null)"
if [ "$state" != "device" ]; then
  echo "[$(ts)] device not ready state=$state" >> "$LOG"
  exit 0
fi
if pgrep -f "scrcpy.*--window-title adb-wechat" >/dev/null 2>&1; then
  exit 0
fi
echo "[$(ts)] scrcpy not running, kickstarting launchd service" >> "$LOG"
launchctl kickstart -k "gui/$(id -u)/$SCRCPY_LABEL" >> "$LOG" 2>&1 || \
  launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/$SCRCPY_LABEL.plist" >> "$LOG" 2>&1
exit 0

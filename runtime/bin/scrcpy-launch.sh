#!/bin/bash
# Resident phone mirroring used by the clipboard watcher (article links are copied on the phone
# and synced to the macOS clipboard by scrcpy). Started by launchd.
# Device serial: $ADB_SERIAL, else service/config.json "adb_serial", else empty (the only connected device).
export PATH="$HOME/bin:$HOME/tools/platform-tools:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
BASE="${WECHAT_LAN_HOME:-$HOME/adb-wechat}"
CFG="$BASE/service/config.json"
SERIAL="${ADB_SERIAL:-}"
if [ -z "$SERIAL" ] && [ -f "$CFG" ]; then
  SERIAL="$(python3 -c "import json,sys;print(json.load(open(sys.argv[1])).get('adb_serial','') or '')" "$CFG" 2>/dev/null)"
fi
SCRCPY_BIN="$(command -v scrcpy || echo "$HOME/bin/scrcpy")"
if [ -n "$SERIAL" ]; then
  exec "$SCRCPY_BIN" -s "$SERIAL" --no-audio --stay-awake --window-title adb-wechat
fi
exec "$SCRCPY_BIN" --no-audio --stay-awake --window-title adb-wechat

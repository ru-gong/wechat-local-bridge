#!/bin/bash
# Usage: type-text.sh '要输入的中文'  -- switches to ADBKeyboard, sends via base64 broadcast. Does NOT press send.
set -e
export PATH="$HOME/bin:$HOME/tools/platform-tools:$PATH"
TEXT="${1:-}"
[ -n "$TEXT" ] || { echo "usage: type-text.sh <text>" >&2; exit 2; }
adb shell ime set com.android.adbkeyboard/.AdbIME >/dev/null
sleep 0.5
B64=$(printf '%s' "$TEXT" | base64 | tr -d '\n')
adb shell am broadcast -a ADB_INPUT_B64 --es msg "$B64" >/dev/null
echo "typed: $TEXT"

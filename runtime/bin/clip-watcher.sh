#!/bin/bash
# Poll macOS clipboard (synced from phone by scrcpy); capture WeChat article links
export PATH="$HOME/bin:$HOME/tools/platform-tools:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
BASE="${WECHAT_LAN_HOME:-$HOME/adb-wechat}"
OUT="$BASE/captured/links.log"
SEEN="$BASE/captured/.seen_hashes"
DEBUG="$BASE/logs/clip-watcher.log"
mkdir -p "$BASE/logs" "$BASE/captured"
touch "$OUT" "$SEEN"
echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] clip-watcher started pid $$" >> "$DEBUG"
last_hash=""
while true; do
  cur="$(pbpaste 2>/dev/null)"
  if [ -n "$cur" ]; then
    h="$(printf %s "$cur" | shasum -a 256 | awk '{print $1}')"
    if [ "$h" != "$last_hash" ]; then
      last_hash="$h"
      case "$cur" in
        *mp.weixin.qq.com*)
          if ! grep -qx "$h" "$SEEN" 2>/dev/null; then
            echo "$h" >> "$SEEN"
            url="$(printf %s "$cur" | grep -oE 'https?://mp\.weixin\.qq\.com[^[:space:]\"<>]+' | head -1)"
            {
              echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] url=${url:-}"
              echo "clipboard: $cur"
              echo "---"
            } >> "$OUT"
            echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] captured $url" >> "$DEBUG"
          fi
          ;;
        *)
          # non-link changes: debug only, no capture
          :
          ;;
      esac
    fi
  fi
  sleep 1
done

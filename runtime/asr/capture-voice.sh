#!/bin/bash
# capture-voice.sh — 一键截录微信语音并本地转写 (macOS host)
#
# 最简流程 (定死, 照着做):
#   1. 先在手机上打开目标会话, 把要录的那条语音气泡滚到屏幕可见;
#   2. 运行本脚本; 带坐标时全自动点播放, 不带坐标时脚本会倒计时提示你点播放;
#   3. 脚本自动: 停常驻 scrcpy/keepalive (clipwatcher 不动) -> 起录制版 scrcpy
#      (playback+dup, 这是唯一能录到微信语音的音源; output 是静音坑)
#      -> 点播放/等你点播放 -> 录满 --duration 秒 -> kill -9 收尾 (录制版 scrcpy
#      对 SIGINT/TERM 不退出, 实测只能 kill -9, WAV 仍可读)
#      -> 检测静音 (峰值过低直接报错, 不拿静音去转写) -> 裁掉静音段 -> 转 16k 单声道
#      -> SenseVoice 本地转写 -> 打印文本;
#   4. 无论成败, 退出时 (trap) 都会恢复常驻三服务并验证 scrcpy 回到运行状态。
#
# 用法:
#   capture-voice.sh [--duration 15] [--tap X Y] [--out-dir DIR]
#     --duration N   录制窗口秒数 (默认 15, 从录制启动后计时, 含点播放前的等待;
#                    4 秒短语音用 --duration 10 就够)
#     --tap X Y      录制就绪后自动 tap 该设备坐标点播放 (坐标来自当次截图确认,
#                    设备 1080x2400; 例 --tap 350 1290)。不给坐标则进入人工模式:
#                    脚本打印倒计时, 你在倒计时内点一下语音气泡 (唯一的动作)。
#   产物: ~/adb-wechat/asr/captures/<YYYYMMDD-HHMMSS>/ 下
#         raw.wav (原始录音) / trim.wav (16k 单声道有效段) / transcript.txt / run.log
#   安全: 本脚本只点你指定的坐标 (或等你点), 不发消息、不点发送/关注。
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
export PATH="$HOME/bin:$HOME/tools/platform-tools:$PATH"
if [ -z "${SERVICE_DIR:-}" ]; then
  if [ -f "$DIR/../service/config.json" ] || [ -d "$DIR/../service" ]; then SERVICE_DIR="$(cd "$DIR/../service" && pwd)"
  else SERVICE_DIR="$HOME/adb-wechat/service"; fi
fi
CFG="$SERVICE_DIR/config.json"
# Device serial: $ADB_SERIAL, else config.json "adb_serial", else empty (adb/scrcpy use the only connected device).
SERIAL="${ADB_SERIAL:-}"
if [ -z "$SERIAL" ] && [ -f "$CFG" ]; then
  SERIAL="$(python3 -c "import json,sys;print(json.load(open(sys.argv[1])).get('adb_serial','') or '')" "$CFG" 2>/dev/null)"
fi
ADB_SEL=(); SCRCPY_SEL=()
if [ -n "$SERIAL" ]; then ADB_SEL=(-s "$SERIAL"); SCRCPY_SEL=(-s "$SERIAL"); fi
adb() { command adb ${ADB_SEL[@]+"${ADB_SEL[@]}"} "$@"; }
SCRCPY_LABEL="${SCRCPY_LAUNCHD_LABEL:-com.wechat-lan-service.scrcpy}"
KEEPALIVE_LABEL="${KEEPALIVE_LAUNCHD_LABEL:-com.wechat-lan-service.keepalive}"
DURATION=15; TAP_X=""; TAP_Y=""; OUT_DIR=""
while [ $# -gt 0 ]; do
  case "$1" in
    --duration) DURATION="$2"; shift 2;;
    --tap) TAP_X="$2"; TAP_Y="$3"; shift 3;;
    --out-dir) OUT_DIR="$2"; shift 2;;
    -h|--help) sed -n '2,30p' "$0"; exit 0;;
    *) echo "ERROR: unknown arg: $1" >&2; exit 2;;
  esac
done
TS=$(date +%Y%m%d-%H%M%S)
[ -n "$OUT_DIR" ] || OUT_DIR="$DIR/captures/$TS"
mkdir -p "$OUT_DIR"
LOG="$OUT_DIR/run.log"
log() { echo "[$(date +%H:%M:%S)] $*" | tee -a "$LOG"; }
START_EPOCH=$(date +%s)
REC_PID=""; SERVICES_STOPPED=0; RESTORE_OK="not-run"; EXIT_CODE=0

restore_services() {
  # 幂等: 无论成败都恢复常驻 scrcpy+keepalive, 并验证三服务; clipwatcher 从不停。
  [ "$SERVICES_STOPPED" = "1" ] || return 0
  local uid_n; uid_n=$(id -u)
  launchctl list 2>/dev/null | grep -q "$SCRCPY_LABEL" || \
    launchctl bootstrap "gui/$uid_n" "$HOME/Library/LaunchAgents/$SCRCPY_LABEL.plist" >>"$LOG" 2>&1
  launchctl list 2>/dev/null | grep -q "$KEEPALIVE_LABEL" || \
    launchctl bootstrap "gui/$uid_n" "$HOME/Library/LaunchAgents/$KEEPALIVE_LABEL.plist" >>"$LOG" 2>&1
  local i pid
  for i in 1 2 3 4 5 6 7 8 9 10; do
    pid=$(launchctl list 2>/dev/null | awk -v l="$SCRCPY_LABEL" '$3==l{print $1}')
    if [ -n "$pid" ] && [ "$pid" != "-" ]; then RESTORE_OK="yes scrcpy_pid=$pid"; break; fi
    sleep 1
  done
  if [ "$RESTORE_OK" = "not-run" ]; then RESTORE_OK="NO - !!! SCRCPY SERVICE NOT RUNNING AFTER RESTORE !!!"; fi
  SERVICES_STOPPED=0
}
on_exit() {
  local rc=$?
  [ -n "$REC_PID" ] && kill -9 "$REC_PID" 2>/dev/null
  restore_services
  log "restore_check: $RESTORE_OK"
  if [ "$RESTORE_OK" = "NO - !!! SCRCPY SERVICE NOT RUNNING AFTER RESTORE !!!" ]; then
    echo "*** WARNING: 常驻 scrcpy 恢复失败, 请手动检查 launchctl list | grep wechat-lan-service ***" | tee -a "$LOG"
  fi
  log "total_elapsed: $(( $(date +%s) - START_EPOCH ))s  exit=$rc  out_dir=$OUT_DIR"
  exit $rc
}
trap on_exit EXIT INT TERM

fail() { log "ERROR: $*"; echo "!!! FAILED: $* !!!" | tee -a "$LOG"; exit 1; }

wake_unlock() {
  # Anti-lockscreen: after resident scrcpy (--stay-awake) stops, the screen can
  # sleep+lock and the tap lands on the lockscreen (hit on 2026-10-19 19:21).
  # No PIN on this phone, so wm dismiss-keyguard returns to the chat UI.
  adb shell input keyevent 224 >/dev/null 2>&1
  adb shell wm dismiss-keyguard >/dev/null 2>&1
  sleep 1
}

log "capture-voice start duration=${DURATION}s tap=${TAP_X:-manual} ${TAP_Y:-} out=$OUT_DIR"
if [ -n "$SERIAL" ]; then command adb devices 2>/dev/null | awk -v s="$SERIAL" '$1==s && $2=="device"{f=1} END{exit !f}' || fail "phone $SERIAL not connected (adb devices)"
else [ "$(command adb devices 2>/dev/null | awk 'NR>1 && $2=="device"' | wc -l | tr -d ' ')" = "1" ] || fail "expected exactly one connected adb device (adb devices)"; fi
[ -x "$DIR/transcribe.sh" ] || fail "transcribe.sh missing"

wake_unlock
# 1) stop resident services (clipwatcher untouched)
UID_N=$(id -u)
launchctl bootout "gui/$UID_N/$SCRCPY_LABEL" >>"$LOG" 2>&1
launchctl bootout "gui/$UID_N/$KEEPALIVE_LABEL" >>"$LOG" 2>&1
SERVICES_STOPPED=1
for i in 1 2 3 4 5; do pgrep -f "scrcpy${SERIAL:+ -s $SERIAL}" >/dev/null || break; sleep 1; done
pgrep -f "scrcpy${SERIAL:+ -s $SERIAL}" >/dev/null && log "note: old scrcpy still exiting, proceeding anyway"
log "resident scrcpy/keepalive stopped (clipwatcher untouched)"

# 2) 起录制 (playback+dup 是关键, output 会录到静音)
RAW="$OUT_DIR/raw.wav"
scrcpy ${SCRCPY_SEL[@]+"${SCRCPY_SEL[@]}"} --no-video --stay-awake --audio-source=playback --audio-dup \
  --record="$RAW" --record-format=wav --audio-codec=raw >>"$LOG" 2>&1 &
REC_PID=$!
log "recording scrcpy started pid=$REC_PID, waiting 4s for server..."
sleep 4
kill -0 "$REC_PID" 2>/dev/null || fail "recording scrcpy died at startup, see run.log tail: $(tail -3 "$LOG")"

# 3) 点播放
wake_unlock
if [ -n "$TAP_X" ]; then
  log "auto-tap voice bubble at ($TAP_X,$TAP_Y)"
  adb shell input tap "$TAP_X" "$TAP_Y" || fail "adb tap failed"
else
  log "MANUAL: 请在接下来 ${DURATION} 秒内点一下目标语音气泡播放 (这是唯一需要你做的动作)"
  for n in 3 2 1; do log "  ... $n"; sleep 1; done
  log "MANUAL window open: now tap the voice bubble"
fi

# 4) 录满时长后收尾 (kill -9: 录制版 scrcpy 不响应 SIGINT/TERM)
REMAIN=$(( DURATION - 4 )); [ "$REMAIN" -lt 3 ] && REMAIN=3
log "recording ${REMAIN}s more..."
sleep "$REMAIN"
kill -9 "$REC_PID" 2>/dev/null; wait "$REC_PID" 2>/dev/null; REC_PID=""
[ -s "$RAW" ] || fail "raw recording file missing/empty: $RAW"
log "recorded: $(ls -lh "$RAW" | awk '{print $5}') $RAW"

# 5) 裁剪 + 静音检测 (静音/无有效段 -> fail, 不转写)
"$DIR/venv/bin/python" "$DIR/trim_voice.py" "$RAW" "$OUT_DIR/trim.wav" 2>&1 | tee -a "$LOG"
TRIM_RC=${PIPESTATUS[0]}
[ "$TRIM_RC" = "0" ] || fail "trim/silence check failed (rc=$TRIM_RC): 录音是静音或没录到语音, 检查是否点了播放、audio-source 是否为 playback。原始录音保留在 $RAW"

# 6) 转写 (为空 -> fail)
"$DIR/transcribe.sh" "$OUT_DIR/trim.wav" "$OUT_DIR/transcript.txt" >>"$LOG" 2>&1 || fail "transcribe.sh failed, see run.log"
# transcribe.py writes the clean text to transcript.txt; its stdout also carries
# funasr notices, so read the file (last line) instead of capturing stdout.
TEXT=$(tail -n 1 "$OUT_DIR/transcript.txt" 2>/dev/null)
[ -n "$(echo "$TEXT" | tr -d '[:space:]')" ] || fail "transcription is empty"
log "transcript: $TEXT"
echo "TRANSCRIPT: $TEXT"
log "done. files: raw.wav trim.wav transcript.txt run.log in $OUT_DIR"
exit 0

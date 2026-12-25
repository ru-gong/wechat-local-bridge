#!/bin/bash
# safe_restart.sh — internal ops command. Maintenance ON (new requests refused), let already queued
# jobs finish, wait (no time limit) until nothing is running or queued, restart via launchd,
# verify /health, then maintenance OFF. Never kills a running job.
# Usage: ./safe_restart.sh [--reason TEXT] [--keep-maintenance] [--poll SEC]
set -u
cd "$(dirname "$0")"
# Python interpreter: $SERVICE_PYTHON, else the bundled venv if present, else python3.
if [ -n "${SERVICE_PYTHON:-}" ]; then P="$SERVICE_PYTHON"
elif [ -x "$HOME/adb-wechat/asr/venv/bin/python" ]; then P="$HOME/adb-wechat/asr/venv/bin/python"
else P="$(command -v python3)"; fi
PORT="${SERVICE_PORT:-$( [ -f config.json ] && "$P" -c "import json;print(int(json.load(open('config.json')).get('port',8765)))" 2>/dev/null || echo 8765)}"
URL="http://127.0.0.1:$PORT"
# launchd label: $SERVICE_LAUNCHD_LABEL, else config.json launchd_labels.service, else the generic default.
LABEL="${SERVICE_LAUNCHD_LABEL:-$( [ -f config.json ] && "$P" -c "import json;print((json.load(open('config.json')).get('launchd_labels') or {}).get('service') or 'com.wechat-lan-service.service')" 2>/dev/null || echo com.wechat-lan-service.service)}"
REASON="safe restart"; KEEP=0; POLL=10
while [ $# -gt 0 ]; do case "$1" in
  --reason) REASON="$2"; shift 2;; --keep-maintenance) KEEP=1; shift;; --poll) POLL="$2"; shift 2;;
  -h|--help) sed -n 2,5p "$0"; exit 0;; *) echo "unknown arg $1"; exit 2;; esac; done
ts(){ date '+%Y-%m-%d %H:%M:%S'; }
KEY=$("$P" -c "import json;print(json.load(open('config.json'))['api_key'])")
busy(){ # prints "running queued" from /jobs + /health
  curl -s -m 10 -H "X-API-Key: $KEY" "$URL/jobs" | "$P" -c "
import json,sys
try: d=json.load(sys.stdin)
except Exception: print('ERR'); sys.exit()
j=d if isinstance(d,list) else d.get('jobs',[])
r=[x['id']+':'+x.get('type','') for x in j if x.get('status')=='running']
q=[x['id']+':'+x.get('type','') for x in j if x.get('status')=='queued']
print(len(r),len(q),' '.join(r+q))"; }
echo "[$(ts)] maintenance ON (drain queued jobs): $REASON"
"$P" maint.py on --reason "$REASON" --retry-after 300 >/dev/null || { echo "cannot set maintenance"; exit 1; }
"$P" -c "import maint;maint.set_drain(True)"
while true; do
  B=$(busy); set -- $B
  if [ "${1:-ERR}" = "ERR" ]; then echo "[$(ts)] /jobs not readable, retrying"; sleep "$POLL"; continue; fi
  QP=$(curl -s -m 10 "$URL/health" | "$P" -c "import json,sys;print(json.load(sys.stdin).get('queue_pending',0))" 2>/dev/null || echo 1)
  if [ "$1" = "0" ] && [ "$2" = "0" ] && [ "$QP" = "0" ]; then echo "[$(ts)] idle: no running/queued job"; break; fi
  echo "[$(ts)] waiting: running=$1 queued=$2 queue_pending=$QP ${*:3}"; sleep "$POLL"
done
"$P" -c "import maint;maint.set_drain(False)"
# final re-check right before restart
set -- $(busy); if [ "$1" != "0" ] || [ "$2" != "0" ]; then echo "[$(ts)] job appeared, aborting (maintenance left ON); rerun"; exit 3; fi
echo "[$(ts)] restarting $LABEL"
launchctl kickstart -k "gui/$(id -u)/$LABEL"; sleep 4
for i in $(seq 1 30); do
  H=$(curl -s -m 5 "$URL/health") && echo "$H" | "$P" -c "import json,sys;sys.exit(0 if json.load(sys.stdin).get('service_ready') else 1)" 2>/dev/null && break; sleep 2; done
echo "$H" | "$P" -c "import json,sys;d=json.load(sys.stdin);print('[health] version',d['service_version'],'ready',d['service_ready'],'wechat',d['wechat_ready'],'queue',d['queue_pending'])" || { echo "[$(ts)] health check FAILED (maintenance left ON)"; exit 4; }
if [ "$KEEP" = "1" ]; then echo "[$(ts)] done; maintenance kept ON"; exit 0; fi
"$P" maint.py off >/dev/null && echo "[$(ts)] maintenance OFF; done"

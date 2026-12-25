"""Maintenance switch. State persisted in maintenance.json next to this file.
CLI: python maint.py on [--reason TEXT] [--retry-after SEC] | off | status"""
import json, os, sys, time, threading
PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "maintenance.json")
_L = threading.Lock()
DEFAULT_REASON = "service under maintenance"
DEFAULT_RETRY = 300

def get():
    try:
        d = json.load(open(PATH, encoding="utf-8"))
    except Exception:
        d = {}
    on = bool(d.get("on"))
    ra = d.get("retry_after", DEFAULT_RETRY)
    if type(ra) is not int or ra < 0: ra = DEFAULT_RETRY
    return {"on": on, "reason": (d.get("reason") or DEFAULT_REASON) if on else None,
            "retry_after": ra if on else None, "since": d.get("since") if on else None}

def draining():
    """Internal (safe_restart): while maintenance is on with drain=true, already-queued jobs still run."""
    try:
        d = json.load(open(PATH, encoding="utf-8"))
    except Exception:
        return False
    return bool(d.get("on")) and bool(d.get("drain"))

def set_drain(flag):
    with _L:
        try:
            d = json.load(open(PATH, encoding="utf-8"))
        except Exception:
            d = {}
        if not d.get("on"):
            return False
        d["drain"] = bool(flag)
        tmp = PATH + ".tmp"
        json.dump(d, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
        os.replace(tmp, PATH)
    return True

def is_on():
    return get()["on"]

def set_state(on, reason=None, retry_after=None):
    d = {"on": bool(on)}
    if on:
        d["reason"] = (reason or DEFAULT_REASON)[:300]
        d["retry_after"] = int(retry_after) if retry_after is not None else DEFAULT_RETRY
        d["since"] = time.strftime("%Y-%m-%d %H:%M:%S %Z")
    with _L:
        tmp = PATH + ".tmp"
        json.dump(d, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
        os.replace(tmp, PATH)
    return get()

def error_body():
    s = get()
    return {"error": s["reason"], "error_code": "MAINTENANCE", "retry_after": s["retry_after"]}

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] not in ("on", "off", "status"):
        print(__doc__); sys.exit(2)
    if a[0] == "status":
        print(json.dumps(get(), ensure_ascii=False)); sys.exit(0)
    reason = a[a.index("--reason") + 1] if "--reason" in a else None
    ra = int(a[a.index("--retry-after") + 1]) if "--retry-after" in a else None
    print(json.dumps(set_state(a[0] == "on", reason, ra), ensure_ascii=False))

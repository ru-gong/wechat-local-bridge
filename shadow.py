"""Shadow evaluation (2026-10-25.10, internal only).

Every local vision judgment is mirrored to a second evaluator in the background. The local
result is always the one used; the mirror never blocks, never alters control flow, and any
failure / timeout is only counted. Records go to shadow.sqlite3 (retention 90 days / 50000).
Config (config.json): "shadow_eval": true|false, "shadow_timeout_s": 3.
Stats: GET /admin/shadow_stats (X-API-Key) or `python shadow.py stats`.
"""
import base64, json, os, re, shutil, sqlite3, sys, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "shadow.sqlite3")
SHOTS = os.path.join(BASE, "shadow_shots")
KEYFILE = os.path.join(BASE, "secrets", "typesafe.key")
URL = "https://api.typesafe.ai/v1/systemone"
RET_DAYS = 90; RET_MAX = 50000; MAX_PENDING = 40; MAX_Q = 6

_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="shadow")
_lock = threading.Lock()
_pending = 0; _inserts = 0
_cfg = {"t": 0, "on": False, "timeout": 3.0}
_mem = {"submitted": 0, "dropped": 0, "errors": 0}

def _conf():
    if time.time() - _cfg["t"] > 10:
        try:
            c = json.load(open(os.path.join(BASE, "config.json"), encoding="utf-8"))
            _cfg.update(on=bool(c.get("shadow_eval", False)), timeout=float(c.get("shadow_timeout_s", 3)))
        except Exception:
            pass
        _cfg["t"] = time.time()
    return _cfg

def _key():
    try:
        return open(KEYFILE, encoding="utf-8").read().strip()
    except Exception:
        return os.environ.get("TYPESAFE_API_KEY", "").strip()

def _db():
    c = sqlite3.connect(DB, timeout=30)
    c.execute("""create table if not exists rec(id integer primary key autoincrement, ts real, at text, job text,
        point text, local text, remote text, agree integer, n_q integer, n_agree integer,
        local_ms integer, remote_ms integer, err text, shot text)""")
    c.execute("create index if not exists rec_ts on rec(ts)")
    c.execute("create index if not exists rec_point on rec(point)")
    return c

def _png_size(path):
    try:
        with open(path, "rb") as f:
            h = f.read(24)
        if h[:8] == b"\x89PNG\r\n\x1a\n":
            return int.from_bytes(h[16:20], "big"), int.from_bytes(h[20:24], "big")
    except Exception:
        pass
    return None

def _task(prompt):
    t = re.split(r"只输出\s*JSON|只输出JSON|输出JSON", prompt)[0]
    return t.strip()[:700]

def _questions(prompt, local):
    """Turn the local JSON answer into checkable questions. Returns {qid: (question, check)}."""
    qs = {}
    if not isinstance(local, dict):
        return qs
    task = _task(prompt)
    norm = "0-1000" in prompt or "归一化" in prompt
    x, y = local.get("x"), local.get("y")
    if isinstance(x, (int, float)) and isinstance(y, (int, float)) and (x or y) and local.get("found", True) is not False:
        qs["loc"] = ({"type": "box", "instructions": f"任务: {task}\n请框出该任务要定位的目标。"}, ("box", float(x), float(y), norm))
    for k, v in local.items():
        if len(qs) >= MAX_Q:
            break
        if k in ("x", "y", "reason", "seen", "description", "text", "seen_text", "input_text") or k.startswith("_"):
            continue
        if isinstance(v, bool):
            qs[f"b_{k}"] = ({"type": "noul", "instructions": f"任务: {task}\n问题: 按该任务, 字段「{k}」的正确答案是 true 吗?"}, ("bool", v))
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            qs[f"n_{k}"] = ({"type": "noul", "instructions": f"任务: {task}\n问题: 按该任务, 字段「{k}」的正确值是 {v} 吗?"}, ("eq", v))
        elif isinstance(v, str) and 0 < len(v) <= 40:
            qs[f"s_{k}"] = ({"type": "noul", "instructions": f"任务: {task}\n问题: 按该任务, 字段「{k}」的正确值是「{v}」吗?"}, ("eq", v))
    return qs

def _judge(check, ans, img_size):
    if not isinstance(ans, dict):
        return None
    if check[0] == "box":
        b = ans.get("box") or {}
        if not b:
            return None
        _, x, y, norm = check
        if norm or not img_size:
            nx, ny = x / 1000.0, y / 1000.0
            if x > 1000 or y > 1000:   # device pixels
                nx, ny = x / 1080.0, y / 2400.0
        else:
            nx, ny = x / img_size[0], y / img_size[1]
        m = 0.03
        return (b.get("left", 0) - m) <= nx <= (b.get("right", 1) + m) and (b.get("top", 0) - m) <= ny <= (b.get("bottom", 1) + m)
    p = ans.get("noul")
    if p is None:
        return None
    if check[0] == "bool":
        return (p >= 0.5) == bool(check[1])
    return p >= 0.5

def submit(image_path, prompt, local, local_ms, point, job):
    """Called after a local judgment. Non-blocking; never raises."""
    global _pending
    try:
        if not _conf()["on"]:
            return
        with _lock:
            if _pending >= MAX_PENDING:
                _mem["dropped"] += 1; return
            _pending += 1; _mem["submitted"] += 1
        data = open(image_path, "rb").read()
        _pool.submit(_run, data, image_path, prompt, local, local_ms, point, job)
    except Exception:
        with _lock:
            _mem["errors"] += 1
            _pending = max(0, _pending - 1)

def _run(data, image_path, prompt, local, local_ms, point, job):
    global _pending, _inserts
    t0 = time.time(); remote = None; err = None; agree = None; n_agree = 0; n_q = 0; per = {}
    try:
        qs = _questions(prompt, local)
        n_q = len(qs)
        if not qs:
            err = "not_comparable"
        else:
            key = _key()
            if not key:
                raise RuntimeError("no evaluator credential")
            body = {"model": "jev-preview", "state": {"screen": "img-screen-1"},
                    "assets": {"img-screen-1": {"type": "image", "format": "png", "data_base64": base64.b64encode(data).decode()}},
                    "questions": {q: v[0] for q, v in qs.items()}}
            req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers={
                "Authorization": "Bearer " + key, "Content-Type": "application/json", "TypeSafe-Danger-Zone-Images": "true"})
            with urllib.request.urlopen(req, timeout=_conf()["timeout"]) as r:
                resp = json.load(r)
            ans = resp.get("answers") or {}
            size = _png_size(image_path)
            res = []
            for q, (_, chk) in qs.items():
                a = ans.get(q); j = _judge(chk, a, size)
                per[q] = {"ans": a, "agree": j}
                if j is not None:
                    res.append(j)
            n_agree = sum(1 for j in res if j)
            agree = (all(res) if res else None)
            remote = per
    except Exception as e:
        msg = str(e)
        err = ("timeout" if "timed out" in msg.lower() else type(e).__name__ + ": " + msg)[:200]
        with _lock:
            _mem["errors"] += 1
    remote_ms = int((time.time() - t0) * 1000)
    try:
        c = _db()
        cur = c.execute("insert into rec(ts,at,job,point,local,remote,agree,n_q,n_agree,local_ms,remote_ms,err,shot) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (time.time(), time.strftime("%Y-%m-%d %H:%M:%S %Z"), job, point,
                         json.dumps(local, ensure_ascii=False)[:2000], json.dumps(remote, ensure_ascii=False)[:4000] if remote else None,
                         None if agree is None else int(agree), n_q, n_agree, int(local_ms or 0), remote_ms, err, None))
        rid = cur.lastrowid
        if agree is False:
            os.makedirs(SHOTS, exist_ok=True)
            dst = os.path.join(SHOTS, f"{rid}.png")
            with open(dst, "wb") as f:
                f.write(data)
            c.execute("update rec set shot=? where id=?", (dst, rid))
        c.commit()
        with _lock:
            _inserts += 1; do_ret = _inserts % 200 == 1
        if do_ret:
            _retention(c)
        c.close()
    except Exception:
        with _lock:
            _mem["errors"] += 1
    finally:
        with _lock:
            _pending = max(0, _pending - 1)

def _retention(c):
    cut = time.time() - RET_DAYS * 86400
    rows = c.execute("select id, shot from rec where ts < ? or id <= (select coalesce(max(id),0) - ? from rec)", (cut, RET_MAX)).fetchall()
    for rid, shot in rows:
        if shot:
            try: os.remove(shot)
            except Exception: pass
    c.execute("delete from rec where ts < ? or id <= (select coalesce(max(id),0) - ? from rec)", (cut, RET_MAX))
    c.commit()

def stats(since_hours=None):
    c = _db()
    w = ""; a = ()
    if since_hours:
        w = "where ts >= ?"; a = (time.time() - float(since_hours) * 3600,)
    rows = c.execute(f"""select point, count(*), sum(agree=1), sum(agree=0), sum(err is not null),
        avg(local_ms), avg(case when err is null then remote_ms end) from rec {w} group by point order by count(*) desc""", a).fetchall()
    c.close()
    pts = []
    for p, n, ag, dis, er, lm, rm in rows:
        cmp_ = (ag or 0) + (dis or 0)
        pts.append({"point": p, "records": n, "compared": cmp_, "agree": ag or 0, "disagree": dis or 0,
                    "agree_rate": round((ag or 0) / cmp_, 3) if cmp_ else None, "not_compared_or_error": er or 0,
                    "avg_local_ms": int(lm or 0), "avg_remote_ms": int(rm or 0)})
    return {"enabled": _conf()["on"], "points": pts, "runtime": dict(_mem, pending=_pending)}

def health():
    try:
        c = _db()
        n, ag, dis, er = c.execute("select count(*), sum(agree=1), sum(agree=0), sum(err is not null) from rec").fetchone()
        c.close()
        return {"enabled": _conf()["on"], "records": n or 0, "compared": (ag or 0) + (dis or 0),
                "agree": ag or 0, "disagree": dis or 0, "not_compared": er or 0}
    except Exception:
        return {"enabled": _conf()["on"], "records": None}

def recent(n=20, disagree_only=False):
    c = _db()
    rows = c.execute(f"select id,at,job,point,local,remote,agree,local_ms,remote_ms,err,shot from rec {'where agree=0' if disagree_only else ''} order by id desc limit ?", (int(n),)).fetchall()
    c.close()
    k = ("id","at","job","point","local","remote","agree","local_ms","remote_ms","err","shot")
    return [dict(zip(k, r)) for r in rows]

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "stats"
    if cmd == "stats":
        print(json.dumps(stats(sys.argv[2] if len(sys.argv) > 2 else None), ensure_ascii=False, indent=1))
    elif cmd in ("recent", "disagree"):
        print(json.dumps(recent(int(sys.argv[2]) if len(sys.argv) > 2 else 20, cmd == "disagree"), ensure_ascii=False, indent=1))

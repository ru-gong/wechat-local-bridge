"""Per-point remote judgment routing with local fallback (v2026-10-25.11)."""
import base64, json, os, re, sqlite3, threading, time, urllib.request, shutil

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "shadow.sqlite3")
SHOTS = os.path.join(HERE, "route_shots")
URL = "https://api.typesafe.ai/v1/systemone"
_lock = threading.Lock()
_n = [0]

def _key():
    k = os.environ.get("TYPESAFE_API_KEY")
    if k: return k.strip()
    try: return open(os.path.join(HERE, "secrets", "typesafe.key")).read().strip()
    except Exception: return ""

def _cfg():
    try: return json.load(open(os.path.join(HERE, "config.json")))
    except Exception: return {}

def _yn(q): return {"type": "noul", "instructions": q}

# ---- point table: signature in local prompt -> questions + mapping back to local JSON shape
def _p_overlay(prompt):
    return {"picker": _yn("Is the WeChat 「选择提醒的人」 (choose who to mention) member picker panel open in `screen`?"),
            "menu": _yn("Is a dark long-press message menu popup (icons like 复制/转发/收藏/删除/引用) shown over the chat in `screen`?")}
def _p_search_page(prompt):
    return {"search_page": _yn("Is `screen` the WeChat search input page: text typed in the top search box, and below it ONLY a list of search suggestions (magnifier-icon rows) or blank space? Answer no if a category tab bar (AI搜索/全部/文章/视频/账号…) or search result cards are shown.")}
def _p_after_suggest(prompt):
    return {"dialog": _yn("Is there a modal dialog box in the center of `screen` (e.g. 用户不存在 with a button)?"),
            "page": {"type": "choice", "instructions": "What kind of WeChat screen is `screen`?",
                     "criteria": {"results": "搜一搜 search results page with a category tab bar (全部/文章/视频…)",
                                  "suggest": "search box with a list of search suggestions below it",
                                  "other": "anything else"}}}
def _p_section(prompt):
    return {"section_cards": _yn("Below the tab bar in `screen`, is the content shown as section cards with headers like 「关键词 - 我的互动」 / 「- 账号」 / 「- 百科」 / 「- 评论」 with 更多 > links, rather than a plain list of articles?")}
def _p_voice(prompt):
    m = re.search(r"中心点是\((\d+),(\d+)\)", prompt)
    if not m or abs(int(m.group(1)) - 200) > 10 or abs(int(m.group(2)) - 120) > 10:
        return None  # off-centre point: not representable -> local
    return {"on_voice": _yn("Does the exact center point of `screen` fall on a WeChat voice message bubble (a bubble with a sound-wave icon and seconds)?")}
def _p_top(prompt):
    return {"at_top": _yn("Is this WeChat article in `screen` scrolled to its very top (the big article title and account name/publish time visible, no cut-off body text above them)?")}
def _p_end(prompt):
    return {"at_end": _yn("Does `screen` show the end-of-article area of a WeChat article, i.e. any of: 写留言 / comment list (留言) / 阅读原文 / 相关阅读 / 推荐阅读 / copyright statement? (The always-present floating like/share toolbar at the very bottom does NOT count.)")}
def _p_perm(prompt):
    return {"perm": _yn("Is a system permission dialog (with buttons like 拒绝 / 允许访问全部, asking to allow access to photos) shown in `screen`?")}
def _p_album(prompt):
    return {"ok": _yn("Is `screen` the WeChat photo picker (top title 图片和视频 or an album name, a grid of photo thumbnails, bottom bar with 预览/原图/发送) with no permission dialog covering it?")}

POINTS = {
    "overlay_check":  ("选择提醒的人」? 是否有深色的消息长按菜单浮层", _p_overlay),
    "search_page":    ("是否是微信顶部带搜索输入框的搜索页", _p_search_page),
    "after_suggest":  ("results=已进入搜一搜结果页", _p_after_suggest),
    "section_cards":  ("是否是分区卡片样式", _p_section),
    "voice_center":   ("中心点是否落在一个微信语音消息气泡上", _p_voice),
    "article_top":    ("是否已到文首", _p_top),
    "article_end":    ("只有出现写留言/留言列表", _p_end),
    "perm_popup":     ("是否有系统权限弹窗", _p_perm),
    "album_page":     ("相册选择页吗", _p_album),
}
LOW, HIGH = 0.3, 0.7   # noul probabilities inside (LOW, HIGH) are low-confidence -> local
MIN_CHOICE_CONF = 0.4

def point_of(prompt):
    for name, (sig, _) in POINTS.items():
        if sig in prompt: return name
    return None

def _prep(img_path):
    """Very small crops are rejected by the remote side: upscale 2x first."""
    data = open(img_path, "rb").read()
    if data[:4] != b"\x89PNG": return data
    w = int.from_bytes(data[16:20], "big"); h = int.from_bytes(data[20:24], "big")
    if min(w, h) >= 300: return data
    out = img_path + ".x2.png"
    try:
        import subprocess
        subprocess.run(["sips", "-z", str(h * 2), str(w * 2), img_path, "--out", out], capture_output=True, timeout=5)
    except Exception:
        try:
            from PIL import Image
            Image.open(img_path).resize((w * 2, h * 2)).save(out)
        except Exception: return data
    try:
        d2 = open(out, "rb").read(); os.remove(out); return d2
    except Exception: return data

def ask(img_path, questions, timeout):
    data = _prep(img_path)
    fmt = "png" if data[:4] == b"\x89PNG" else "jpg"
    body = {"model": "jev-preview", "state": {"screen": "img-screen-1"},
            "assets": {"img-screen-1": {"type": "image", "format": fmt, "data_base64": base64.b64encode(data).decode()}},
            "questions": questions}
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": "Bearer " + _key(), "Content-Type": "application/json",
                 "TypeSafe-Danger-Zone-Images": "true"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())

def _answers(resp):
    a = resp.get("answers", resp)
    return a if isinstance(a, dict) else {}

def remote(point, img_path, prompt, timeout=3.0):
    """-> (obj or None, conf, ms, reason). None means: use local."""
    qf = POINTS[point][1](prompt)
    if not qf: return None, None, 0, "not_applicable"
    t = time.time()
    try:
        resp = ask(img_path, qf, timeout)
    except Exception as e:
        return None, None, int((time.time() - t) * 1000), ("timeout" if "timed out" in str(e) else "error:" + str(e)[:80])
    ms = int((time.time() - t) * 1000)
    ans = _answers(resp); out = {}; confs = []
    for k, q in qf.items():
        v = ans.get(k)
        if not isinstance(v, dict): return None, None, ms, f"missing:{k}"
        if q["type"] == "noul":
            p = v.get("noul")
            if not isinstance(p, (int, float)): return None, None, ms, f"bad:{k}"
            confs.append(abs(p - 0.5) * 2)
            if LOW < p < HIGH: return None, min(confs), ms, f"low_conf:{k}={p:.2f}"
            out[k] = p >= 0.5
        else:
            c = v.get("confidence"); ch = v.get("choice")
            if ch not in q["criteria"]: return None, None, ms, f"bad:{k}"
            confs.append(float(c or 0))
            if (c or 0) < MIN_CHOICE_CONF: return None, c, ms, f"low_conf:{k}={c}"
            out[k] = ch
    if point == "after_suggest": out["text"] = ""
    return out, (min(confs) if confs else None), ms, ""

def _db():
    c = sqlite3.connect(DB, timeout=5)
    c.execute("CREATE TABLE IF NOT EXISTS dec(id INTEGER PRIMARY KEY, ts REAL, at TEXT, job TEXT, point TEXT, mode TEXT, result TEXT, conf REAL, ts_ms INTEGER, fallback INTEGER, reason TEXT, local_ms INTEGER, shot TEXT)")
    return c

def log(job, point, mode, result, conf, ts_ms, fallback, reason, local_ms=None, img=None):
    try:
        shot = ""
        with _lock:
            c = _db()
            cur = c.execute("INSERT INTO dec(ts,at,job,point,mode,result,conf,ts_ms,fallback,reason,local_ms,shot) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (time.time(), time.strftime("%Y-%m-%d %H:%M:%S"), job, point, mode, json.dumps(result, ensure_ascii=False)[:500],
                 conf, ts_ms, int(bool(fallback)), reason, local_ms, ""))
            rid = cur.lastrowid
            if img and (fallback or reason.startswith("low_conf")):
                os.makedirs(SHOTS, exist_ok=True)
                shot = os.path.join(SHOTS, f"{rid}.png")
                shutil.copy(img, shot)
                c.execute("UPDATE dec SET shot=? WHERE id=?", (shot, rid))
            c.commit()
            _n[0] += 1
            if _n[0] % 200 == 0:
                cut = time.time() - 90 * 86400
                for (s,) in c.execute("SELECT shot FROM dec WHERE ts<? AND shot!=''", (cut,)).fetchall():
                    try: os.remove(s)
                    except Exception: pass
                c.execute("DELETE FROM dec WHERE ts<?", (cut,)); c.commit()
            c.close()
    except Exception:
        pass

def route_for(point):
    r = (_cfg().get("judge_routing") or {})
    return r.get(point, "local")

def stats(hours=24):
    c = _db(); cut = time.time() - hours * 3600
    rows = c.execute("SELECT point, mode, COUNT(*), SUM(fallback), AVG(ts_ms), AVG(local_ms) FROM dec WHERE ts>=? GROUP BY point, mode", (cut,)).fetchall()
    c.close()
    return [{"point": p, "mode": m, "n": n, "fallback": f, "avg_remote_ms": round(a or 0), "avg_local_ms": round(l or 0) if l else None} for p, m, n, f, a, l in rows]

def recent(n=50, fallback_only=False):
    c = _db(); c.row_factory = sqlite3.Row
    q = "SELECT * FROM dec" + (" WHERE fallback=1" if fallback_only else "") + " ORDER BY id DESC LIMIT ?"
    rows = [dict(r) for r in c.execute(q, (n,)).fetchall()]; c.close(); return rows

if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "stats"
    if cmd == "stats": print(json.dumps(stats(float(sys.argv[2]) if len(sys.argv) > 2 else 24), ensure_ascii=False, indent=1))
    elif cmd == "recent": print(json.dumps(recent(int(sys.argv[2]) if len(sys.argv) > 2 else 30), ensure_ascii=False, indent=1))
    elif cmd == "fallbacks": print(json.dumps(recent(int(sys.argv[2]) if len(sys.argv) > 2 else 30, True), ensure_ascii=False, indent=1))

# ---------------------------------------------------------------------------
# .12 context points: the question depends on a target (name / text) given by the caller.
# Answers: noul p<=LOW -> no, p>=HIGH -> yes, otherwise low confidence -> local.
BOX_MIN_CONF = 0.4

def _q(t, s): return {"type": t, "instructions": s}

def _bx(b):
    """box -> (x, y) centre on the 0-1000 grid"""
    return (round((b["left"] + b["right"]) / 2 * 1000), round((b["top"] + b["bottom"]) / 2 * 1000))

def _c_chatrow(ctx):
    n = ctx["name"]
    return {"has": _q("noul", f"In the WeChat chat list in `screen`, is there a chat row whose title (the name on the first line of the row, not the gray message preview below it) is exactly 「{n}」? Every character must be identical: a title that is longer (has extra characters), shorter, or only similar does NOT count. Ignore emoji in titles."),
            "multi": _q("noul", f"In the WeChat chat list in `screen`, are there two or more different chat rows whose titles are each exactly 「{n}」 (every character identical, ignoring emoji)?"),
            "box": _q("box", f"the chat row whose title is exactly 「{n}」 in the chat list in `screen`")}

def _m_chatrow(a, ctx):
    if a["has"] is False: return {"count": 0}
    if a["multi"] is True: return {"count": 2}
    x, y = a["box"]; return {"count": 1, "x": x, "y": y}

def _c_member(ctx):
    n = ctx["name"]
    return {"typed": _q("noul", f"In the 「选择提醒的人」 panel in `screen`, does the search box at the top contain exactly the typed text 「{n}」 (not just the gray placeholder 搜索)?"),
            "has": _q("noul", f"In the member list of the 「选择提醒的人」 panel in `screen`, NOT counting rows under the 「最常提醒」 header, is there a member row whose name is exactly 「{n}」? Every character must be identical: a longer, shorter or only similar name does NOT count. Ignore emoji. Text in the search box does not count."),
            "multi": _q("noul", f"In the member list of the 「选择提醒的人」 panel in `screen`, NOT counting rows under the 「最常提醒」 header, are there two or more member rows whose names are each exactly 「{n}」 (ignoring emoji)?"),
            "box": _q("box", f"the member row whose name is exactly 「{n}」 in the member list of `screen` (not a row under 「最常提醒」, not the search box)")}

def _m_member(a, ctx):
    n = ctx["name"]
    if a["typed"] is False: return {"search_text": "", "rows": []}
    if a["has"] is False: return {"search_text": n, "rows": []}
    if a["multi"] is True: return {"search_text": n, "rows": [{"name": n}, {"name": n}]}
    x, y = a["box"]; return {"search_text": n, "rows": [{"name": n, "section": "", "x": x, "y": y, "_remote": True}]}

def _side(ctx):
    if ctx.get("sender") == "me": return "a green message bubble on the right side (my own message)"
    if ctx.get("group"): return f"a white message bubble on the left side whose sender name shown above it is 「{ctx['sender']}」"
    return "a white message bubble on the left side (a message from the other person)"

def _c_quote(ctx):
    t, sd = ctx["text"], _side(ctx)
    rule = "Do not count the gray quoted-message snippets shown under bubbles (like 「name：text」), timestamps, system notices, the input box, or bubbles where the text is only part of a longer text."
    return {"has": _q("noul", f"In the WeChat chat in `screen`, is there {sd} whose entire text is exactly 「{t}」 (every character identical)? {rule}"),
            "multi": _q("noul", f"In the WeChat chat in `screen`, are there two or more separate bubbles, each being {sd} whose entire text is exactly 「{t}」? {rule}"),
            "box": _q("box", f"{sd} whose entire text is exactly 「{t}」 in `screen`")}

def _m_quote(a, ctx):
    if a["has"] is False: return {"count": 0}
    if a["multi"] is True: return {"count": 2}
    x, y = a["box"]; return {"count": 1, "x": x, "y": y}

def _c_qmenu(ctx):
    t = ctx["text"]
    return {"menu": _q("noul", "Is a dark long-press message menu (icons such as 复制/转发/收藏/删除/引用) shown in `screen`?"),
            "sel": _q("noul", f"In `screen`, is the highlighted message bubble (the one selected by the long press, with green selection handles) one whose entire text is exactly 「{t}」?"),
            "box": _q("box", "the 引用 (quote) button in the dark long-press menu in `screen`")}

def _m_qmenu(a, ctx):
    if a["menu"] is False: return {"menu": False}
    if a["sel"] is False: return {"menu": True, "selected_text": "", "quote_x": 0, "quote_y": 0}
    x, y = a["box"]; return {"menu": True, "selected_text": ctx["text"], "quote_x": x, "quote_y": y}

def _c_picker(ctx):
    return {"picker": _q("noul", "Is the WeChat 「选择提醒的人」 (choose who to mention) member picker panel open in `screen`?"),
            "box": _q("box", "the search input box (placeholder 搜索 or typed text) at the top of the 「选择提醒的人」 member picker panel in `screen`")}

def _m_picker(a, ctx):
    if a["picker"] is False: return {"picker": False}
    x, y = a["box"]; return {"picker": True, "search_x": x, "search_y": y}

# which answers are needed depends on earlier answers: (key, needed_if)
CTX_POINTS = {
    "chat_row":     (_c_chatrow, _m_chatrow, [("has", None), ("multi", ("has", True)), ("box", ("multi", False))]),
    "member_row":   (_c_member, _m_member, [("typed", None), ("has", ("typed", True)), ("multi", ("has", True)), ("box", ("multi", False))]),
    "quote_target": (_c_quote, _m_quote, [("has", None), ("multi", ("has", True)), ("box", ("multi", False))]),
    "quote_menu":   (_c_qmenu, _m_qmenu, [("menu", None), ("sel", ("menu", True)), ("box", ("sel", True))]),
    "mention_picker": (_c_picker, _m_picker, [("picker", None), ("box", ("picker", True))]),
}

def remote_ctx(point, img_path, ctx, timeout=3.0):
    """-> (obj or None, conf, ms, reason). All questions go in one request; None = use local."""
    qb, mp, order = CTX_POINTS[point]
    qs = qb(ctx); t = time.time()
    try:
        resp = ask(img_path, qs, timeout)
    except Exception as e:
        return None, None, int((time.time() - t) * 1000), ("timeout" if "timed out" in str(e) else "error:" + str(e)[:80])
    ms = int((time.time() - t) * 1000)
    raw = _answers(resp); a = {}; confs = []
    for k, need in order:
        if need is not None and a.get(need[0]) is not need[1]:
            continue
        v = raw.get(k)
        if not isinstance(v, dict): return None, None, ms, f"missing:{k}"
        if qs[k]["type"] == "noul":
            p = v.get("noul")
            if not isinstance(p, (int, float)): return None, None, ms, f"bad:{k}"
            confs.append(abs(p - 0.5) * 2)
            if LOW < p < HIGH: return None, min(confs), ms, f"low_conf:{k}={p:.2f}"
            a[k] = p >= 0.5
        else:
            b = v.get("box"); c = float(v.get("confidence") or 0)
            confs.append(c)
            if not isinstance(b, dict) or c < BOX_MIN_CONF: return None, c, ms, f"low_conf:{k}={c:.2f}"
            a[k] = _bx(b)
    return mp(a, ctx), (min(confs) if confs else None), ms, ""

# ---- .13 coordinate points ----
def _c_tab(ctx):
    n = ctx["name"]
    return {"has": _q("noul", f"Is `screen` a WeChat 搜一搜 search results page whose category tab row at the top contains a tab labelled exactly 「{n}」?"),
            "box": _q("box", f"the 「{n}」 tab label in the category tab row at the top of `screen`")}
def _m_tab(a, ctx):
    if a["has"] is False: return {"found": False}
    x, y = a["box"]; return {"found": True, "x": x, "y": y}
def _c_sug(ctx):
    return {"has": _q("noul", "Is `screen` a WeChat search suggestion list with a gray heading 「搜索网络结果」 followed by at least one suggestion row?"),
            "box": _q("box", "the first suggestion row (magnifier icon + search term) directly below the gray heading 「搜索网络结果」 in `screen`")}
def _c_panel(ctx):
    n = ctx["label"]
    return {"has": _q("noul", f"Is the WeChat chat attachment (+) panel open at the bottom of `screen`, containing an icon whose label is exactly 「{n}」?"),
            "box": _q("box", f"the icon labelled exactly 「{n}」 in the attachment (+) panel at the bottom of `screen` (the icon tile above that label)")}
CTX_POINTS.update({
    "search_tab": (_c_tab, _m_tab, [("has", None), ("box", ("has", True))]),
    "suggest_row": (_c_sug, _m_tab, [("has", None), ("box", ("has", True))]),
    "panel_icon": (_c_panel, _m_tab, [("has", None), ("box", ("has", True))]),
})

# ---- .14 search-open ----
_SR = ("in the 「联系人」 (contacts) or 「群聊」 (group chats) sections of the WeChat search results in `screen` "
       "(NOT rows under 聊天记录, 搜索网络结果, 关注的服务号, 公众号, 小程序, 功能, 收藏 or any other section)")
def _c_srow(ctx):
    n = ctx["name"]
    rule = (f"The row's title must be exactly 「{n}」, every character identical (ignore emoji, and ignore a trailing member count like (2) or (11) after a group name); "
            "a longer, shorter or only similar title does NOT count; the gray 包含/含 line under a group does not count.")
    return {"has": _q("noul", f"Is there a row {_SR} whose title is exactly 「{n}」? {rule}"),
            "multi": _q("noul", f"Are there two or more different rows {_SR} whose titles are each exactly 「{n}」? {rule}"),
            "box": _q("box", f"the row {_SR} whose title is exactly 「{n}」")}
CTX_POINTS["search_row"] = (_c_srow, _m_chatrow, [("has", None), ("multi", ("has", True)), ("box", ("multi", False))])

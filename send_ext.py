"""2026-10-25.1: group @mentions and quote-reply for send jobs (attached to wechat_ops.Ops)."""
import os, re, time
import wechat_ops as W
from wechat_ops import Ops, OpsError, adb, run, title_matches, SCALE, strip_emoji

def _nn(s):
    # name compare: emoji are not part of the strict match (2026-10-25.2)
    return strip_emoji(_norm(s))

def _norm(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()

def _is_group_title(t):
    return bool(re.search(r"[（(]\d+[)）]\s*$", str(t or "")))

def _green_button(self, orig, x0=820, y0=1700, w=260, h=700):
    """Deterministic: find the green 发送 button near the input row; returns device (x,y) or None."""
    crop = os.path.join(self.workdir, f"btn_{int(time.time()*1000)}.png")
    run(f"sips --cropToHeightWidth {h} {w} --cropOffset {y0} {x0} '{orig}' --out '{crop}' >/dev/null 2>&1")
    try:
        cw, ch, bpp, rows = W._png_rows(crop)
    except Exception as e:
        self.log(f"green button decode failed {e}"); return None
    pts = []
    for y in range(0, ch, 3):
        r = rows[y]
        for x in range(0, cw, 3):
            R, G, B = r[x*bpp], r[x*bpp+1], r[x*bpp+2]
            if G > 150 and R < 90 and B < 150 and G - R > 90:
                pts.append((x, y))
    if len(pts) < 150:
        self.log(f"green button: not found ({len(pts)} px)"); return None
    # take the lowest cluster (button sits on the input row)
    ys = sorted(p[1] for p in pts); ymax = ys[-1]
    cl = [p for p in pts if p[1] > ymax - 140]
    cx = sum(p[0] for p in cl) / len(cl) + x0; cy = sum(p[1] for p in cl) / len(cl) + y0
    self.log(f"green button at ({cx:.0f},{cy:.0f}) px={len(cl)}")
    return int(cx), int(cy)

def _menu_box(path):
    w, h, bpp, rows = W._png_rows(path)
    ys = []; xs = []
    for y in range(150, h - 150, 6):
        r = rows[y]; c = []
        for x in range(0, w, 6):
            R, G, B = r[x*bpp], r[x*bpp+1], r[x*bpp+2]
            if 45 < R < 100 and abs(R-G) < 8 and abs(G-B) < 8:
                c.append(x)
        if len(c) > 60:
            ys.append(y); xs += c
    if len(ys) < 20: return None
    # largest contiguous block
    blocks=[]; cur=[ys[0]]
    for y in ys[1:]:
        if y - cur[-1] <= 12: cur.append(y)
        else: blocks.append(cur); cur=[y]
    blocks.append(cur); b=max(blocks,key=len)
    xs=sorted(xs); return xs[len(xs)//50], b[0], xs[-len(xs)//50-1], b[-1]

def _tapn(self, x, y):
    self.tap(float(x) * 1080 / 1000, float(y) * 2400 / 1000)

def _quote_close_point(self, orig):
    crop = os.path.join(self.workdir, f"qx_{int(time.time()*1000)}.png")
    run(f"sips --cropToHeightWidth 300 300 --cropOffset 2080 620 '{orig}' --out '{crop}' >/dev/null 2>&1")
    try:
        w, h, bpp, rows = W._png_rows(crop)
    except Exception:
        return None
    pts = [(x, y) for y in range(0, h, 2) for x in range(0, w, 2)
           if abs(rows[y][x*bpp] - rows[y][x*bpp+1]) < 8 and abs(rows[y][x*bpp+1] - rows[y][x*bpp+2]) < 8 and 150 < rows[y][x*bpp] < 205]
    if len(pts) < 120:
        return None
    xs = sorted(p[0] for p in pts); ys = sorted(p[1] for p in pts)
    return xs[len(xs)//2] + 620, ys[len(ys)//2] + 2080

_INPUT_Q = ("看微信聊天页底部。input_text: 照抄输入框(白色输入框本身)里用户打的文字, 没有就填空; 注意输入框下方的灰色引用预览条不是输入框, "
            "它里面的文字不要填进 input_text。quote_bar: 输入框下方是否有灰色引用预览条(右端带圆形×); quote_text: 照抄引用预览条里的文字, 没有填空。")

def _input_only(obj):
    """2026-10-25.8: text that is really in the input box. The model sometimes copies the
    quote-bar text into input_text; drop it when it is (part of) the quote preview."""
    sq = lambda x: re.sub(r"[\s\u2005…\.]+", "", str(x or ""))
    inp = sq(obj.get("input_text")); qt = sq(obj.get("quote_text"))
    if obj.get("quote_bar") and qt and inp:
        if inp in qt or qt in inp and inp.replace(qt, "", 1) == "":
            return ""
        if inp.endswith(qt): inp = inp[: -len(qt)]
        elif inp.startswith(qt): inp = inp[len(qt):]
    return inp

def _clear_draft(self):
    """Remove anything typed and any pending quote bar so nothing is left behind."""
    try:
        # an open @ picker / long-press menu owns the focus: close it first (back), then clear the chat input
        o, s = self.screenshot("clear_pre.png")
        for _ in range(2):
            pre = self._vjx(s, "看这张微信截图。屏幕上是否能看到标题文字「选择提醒的人」? 是否有深色的消息长按菜单浮层(复制/转发/引用等图标)? 只输出JSON {\"picker\":true/false,\"menu\":true/false}", 300)
            self.log(f"clear overlay check: {pre}")
            if not (pre.get("picker") or pre.get("menu")):
                break
            self.back(); time.sleep(1.2)
            o, s = self.screenshot("clear_pre2.png")
        adb("shell am broadcast -a ADB_CLEAR_TEXT"); time.sleep(0.8)
        for k in range(3):
            o, s = self.screenshot(f"clear_chk{k}.png")
            obj = self._vjx(s, _INPUT_Q + "只输出JSON {\"input_text\":\"...\",\"quote_bar\":true/false,\"quote_text\":\"...\"}", 400)
            self.log(f"clear check {k}: {obj}")
            if _input_only(obj):
                for _ in range(30): adb("shell input keyevent 67")
                adb("shell am broadcast -a ADB_CLEAR_TEXT"); time.sleep(0.8); continue
            if not obj.get("quote_bar"):
                return True
            pt = _quote_close_point(self, o)
            self.log(f"quote close point {pt}")
            if not pt:
                return False
            self.tap(*pt); time.sleep(1.2)
        return False
    except Exception as e:
        self.log(f"clear draft failed: {e}"); return False

def _seek_bottom(self):
    import hashlib
    last = None; same = 0
    for _ in range(25):
        self.swipe_small(270, 900, 270, 300, ms=150); time.sleep(0.3)
        o, _s = self.screenshot("qbottom.png")
        c = o.replace(".png", "_a.png")
        run(f"sips --cropToHeightWidth 1500 1080 --cropOffset 300 0 '{o}' --out '{c}' >/dev/null 2>&1")
        h = hashlib.md5(open(c if os.path.exists(c) else o, "rb").read()).hexdigest()
        if h == last:
            same += 1
            if same >= 2: return
        else:
            same = 0
        last = h

def _bubble_matches(m, quote, to, group):
    if m.get("type") in ("time", "system"):
        return False
    if _norm(m.get("text")) != _norm(quote["text"]):
        return False
    want = "me" if quote["sender"] == "me" else _nn(quote["sender"])
    if group:
        snd = "me" if m.get("sender") == "me" else _nn(m.get("sender"))
    else:
        snd = "me" if m.get("sender") == "me" else _nn(to)
    return snd == want

def _apply_quote(self, to, quote, group, max_screens=4):
    """Find the exact message (sender + text [+ time_section]) and arm WeChat's 引用. Raises QUOTE_NOT_FOUND."""
    self._progress("quote_locate", screens=max_screens)
    _seek_bottom(self)
    want_ts = _norm(quote.get("time_section"))
    for sc in range(max_screens):
        time.sleep(1.2)
        orig, small = self.screenshot(f"qscan{sc}.png")
        _snd = "me" if quote.get("sender") == "me" else _nn(quote.get("sender"))
        rq = None
        if not want_ts and (group or _snd in ("me", _nn(to))):
            rq = self._ctxj("quote_target", small, {"text": _norm(quote["text"]), "sender": _snd, "group": bool(group)}, lambda: None)
            if rq is not None:
                self.log(f"quote scan {sc}: remote {rq}")
                if rq.get("count", 0) > 1:
                    raise OpsError("QUOTE_NOT_FOUND", "quote_locate", "more than one message matches the quote locator exactly; add time_section")
                if rq.get("count") == 1:
                    m = {"x": rq["x"], "y": rq["y"], "sender": quote.get("sender"), "_grid": 1000}
                    if _arm_quote(self, m, quote, group):
                        return {"screen": sc}
                    raise OpsError("QUOTE_NOT_FOUND", "quote_select", "matching message found but it could not be selected for quoting")
                self.swipe_small(270, 300, 270, 900, ms=600); time.sleep(0.8)
                continue
        msgs = self.extract_messages(small, screen=sc, group=group)
        cur_ts = None; hits = []
        for m in msgs:
            if m.get("type") == "time":
                cur_ts = _norm(m.get("text")); continue
            if _bubble_matches(m, quote, to, group):
                hits.append((m, cur_ts))
        self.log(f"quote scan {sc}: {len(msgs)} msgs, hits={[(h[0].get('text'), h[1]) for h in hits]}")
        if want_ts:
            hits = [h for h in hits if h[1] == want_ts]
        if len(hits) > 1:
            raise OpsError("QUOTE_NOT_FOUND", "quote_locate", "more than one message matches the quote locator exactly; add time_section")
        if len(hits) == 1:
            m = hits[0][0]
            cx = [float(z.get("x") or 0) for z in msgs if z.get("type") in ("time", "system")]
            m["_grid"] = 1000   # .8: full-screen vision coords are always the 0-1000 grid
            if _arm_quote(self, m, quote, group):
                return {"screen": sc}
            raise OpsError("QUOTE_NOT_FOUND", "quote_select", "matching message found but it could not be selected for quoting")
        self.swipe_small(270, 300, 270, 900, ms=600); time.sleep(0.8)
    raise OpsError("QUOTE_NOT_FOUND", "quote_locate", "no message matches the quote locator exactly in the recent part of the chat")

def _arm_quote(self, m, quote, group):
    side = "右侧绿色" if m.get("sender") == "me" else "左侧白色"
    txt = _norm(quote["text"])
    try:
        x, y = float(m.get("x") or 0), float(m.get("y") or 0)
    except Exception:
        x = y = 0
    if not (0 < x <= 1000 and 0 < y <= 1200):
        return False
    g540 = (x * 2, y * 2); g1000 = (x * 1080 / 1000, y * 2400 / 1000)
    cands = [g540, g1000] if m.get("_grid") == 540 else [g1000, g540]
    self.log(f"quote target grid={m.get('_grid')} cands={cands}")
    for k, (xd, yd) in enumerate(cands):
        xd = max(60, min(1020, xd)); yd = max(260, min(2050, yd))
        adb(f"shell input swipe {int(xd)} {int(yd)} {int(xd)} {int(yd)} 900"); time.sleep(1.5)
        o2, s2 = self.screenshot(f"qmenu{k}.png")
        try:
            menu = self._ctxj("quote_menu", s2, {"text": txt}, lambda: self._vjx(s2, "看这张微信截图。是否弹出了消息长按菜单(深色浮层, 含 复制/转发/收藏/删除/引用 等图标)? 被选中(高亮)的那条消息文字是什么? 只输出JSON {\"menu\":true/false,\"selected_text\":\"...\",\"quote_x\":0,\"quote_y\":0} , quote_x/quote_y 为菜单里「引用」按钮的中心坐标, 坐标用0-1000归一化(左上角0,0, 右下角1000,1000)。", 600))
        except Exception as e:
            self.log(f"quote menu check unparsable: {e}"); menu = {"menu": False}
        self.log(f"quote menu {k}: {menu}")
        if not menu.get("menu"):
            continue
        if _norm(menu.get("selected_text")) != txt:
            self.back(); time.sleep(0.8); continue
        qx, qy = float(menu.get("quote_x") or 0), float(menu.get("quote_y") or 0)
        try:
            mb = _menu_box(o2)
        except Exception:
            mb = None
        if mb and (mb[2] - mb[0]) > 400 and (mb[3] - mb[1]) > 250:
            # 引用 is the first item of the menu's second row (job dc2ef58f4e4e)
            qx = (mb[0] + 0.10 * (mb[2] - mb[0])) / 1.08; qy = (mb[1] + 0.73 * (mb[3] - mb[1])) / 2.4
            self.log(f"quote menu box {mb} -> point n=({qx:.0f},{qy:.0f})")
        if qx <= 0 or qy <= 0:
            self.back(); return False
        # guard: confirm the point really is 引用 (never 删除/转发)
        o3, s3 = self.screenshot("qmenu_chk.png")
        chk = self._vjx(s3, f"看这张微信截图归一化坐标(0-1000)({int(qx)},{int(qy)})附近的菜单按钮, 它的文字标签是什么? 只输出JSON {{\"label\":\"...\"}}", 300)
        if _norm(chk.get("label")) != "引用":
            self.log(f"quote guard: label at point is {chk}; abort"); self.back(); return False
        _tapn(self, qx, qy); time.sleep(1.2)
        o4, s4 = self.screenshot("qbar.png")
        bar = self._vjx(s4, "看微信聊天页底部。输入框下方是否出现灰色引用预览条? 照抄预览条里的文字。只输出JSON {\"quote_bar\":true/false,\"text\":\"...\"}", 400)
        self.log(f"quote bar: {bar}")
        bt = _norm(bar.get("text")).replace(":", "：")
        body = bt.split("：", 1)[1].strip() if "：" in bt else bt
        if bar.get("quote_bar") and (body == txt or (len(txt) > 12 and txt.startswith(body.rstrip("…. ")) and len(body) >= 8)):
            if group and quote["sender"] != "me" and "：" in bt and _nn(bt.split("：", 1)[0]) != _nn(quote["sender"]):
                _clear_draft(self); return False
            return True
        _clear_draft(self); return False
    return False

def _insert_mention(self, nick, _dup_ok=False):
    """Type '@', pick the member whose name equals nick exactly (unique) from WeChat's @ picker."""
    core = _nn(nick)
    if not core:
        raise OpsError("MEMBER_NOT_FOUND", "mention", "mention name is empty after removing emoji")
    self.type_text("@"); time.sleep(1.5)
    o, s = self.screenshot("at_picker.png")
    pk = self._ctxj("mention_picker", s, {}, lambda: self._vjx(s, "看这张微信截图。是否弹出了「选择提醒的人」面板? 只输出JSON {\"picker\":true/false,\"search_x\":0,\"search_y\":0} , search_x/y 为面板里搜索框中心, 坐标用0-1000归一化(左上角0,0, 右下角1000,1000)。", 400))
    self.log(f"picker: {pk}")
    if not pk.get("picker"):
        raise OpsError("MEMBER_NOT_FOUND", "mention", "member picker did not open")
    sx, sy = pk.get("search_x", 500), pk.get("search_y", 335)
    rows, st = [], ""
    for ty in (sy, sy + 55, 335):
        _tapn(self, sx, ty); time.sleep(1)
        self.type_text(core); time.sleep(1.8)
        o, s = self.screenshot("at_search.png")
        res = self._ctxj("member_row", s, {"name": core}, lambda: self._vjx(s, "这是微信「选择提醒的人」面板。照抄顶部搜索框里已输入的文字(只有灰色占位符「搜索」则填空)。再逐行照抄列表中每个成员显示的名字(只要名字那一行的大字, 不要灰色小字/拼音), 给出该行所属分组标题(如「最常提醒」或字母, 没有分组标题填空)及该行中心坐标(坐标用0-1000归一化(左上角0,0, 右下角1000,1000))。只输出JSON {\"search_text\":\"...\",\"rows\":[{\"name\":\"...\",\"section\":\"...\",\"x\":0,\"y\":0}]} , 没有结果输出空数组。", 800))
        st = _norm(res.get("search_text"))
        rows = [r for r in (res.get("rows") or []) if isinstance(r, dict) and "最常" not in str(r.get("section") or "")]
        self.log(f"mention search tap y={ty} search_text={st!r}")
        if _nn(st) == core:
            break
        adb("shell am broadcast -a ADB_CLEAR_TEXT"); time.sleep(0.8)
    if _nn(st) != core:
        raise OpsError("MEMBER_NOT_FOUND", "mention", f"mention {nick!r}: member search could not be used")
    exact = [r for r in rows if _nn(r.get("name")) == core]
    self.log(f"mention {nick!r}: rows={rows} exact={len(exact)}")
    if len(exact) != 1 and not (_dup_ok and exact):
        why = "no group member has exactly this name" if not exact else "more than one group member has exactly this name"
        raise OpsError("MEMBER_NOT_FOUND", "mention", f"mention {nick!r}: {why}")
    r = exact[0]
    # vision row coordinates are unreliable (job de15ead9f16b); search results
    # are a plain list right below the confirmed search box, ~55/1000 per row.
    try:
        idx = sorted(rows, key=lambda q: float(q.get("y") or 0)).index(r)
    except Exception:
        idx = 0
    if r.get("_remote"):
        _tapn(self, 300, float(r.get("y"))); time.sleep(1.5)
    else:
        _tapn(self, 300, ty + 63 + idx * 55); time.sleep(1.5)
    o, s = self.screenshot("at_done.png")
    chk = self._vjx(s, "看微信聊天页。「选择提醒的人」面板是否已关闭? 照抄底部输入框中的完整文字。只输出JSON {\"picker_closed\":true/false,\"input_text\":\"...\"}", 400)
    self.log(f"mention inserted? {chk}")
    it = _norm(chk.get("input_text"))
    if not chk.get("picker_closed") and ("@" + core) in strip_emoji(it.replace("\u2005", " ")):
        # picker_closed is sometimes misjudged while the input already holds the mention (v12 verify); re-check the page
        st2 = self.page_state(s)
        self.log(f"mention picker re-check: {st2}")
        if st2.get("page") == "chat" and not st2.get("has_bottom_tabs"):
            chk["picker_closed"] = True
    if not chk.get("picker_closed") or ("@" + core) not in strip_emoji(it.replace("\u2005", " ")):
        raise OpsError("MEMBER_NOT_FOUND", "mention", f"mention {nick!r} could not be inserted")
    return it

def send_text_ext(self, to, text, mentions=None, quote=None, _dry=False):
    mentions = list(mentions or [])
    self.send_step = "open_chat"
    oc = self.open_conversation(to) or {}
    o, s = self.screenshot("ext_open.png")
    st = self.page_state(s); title = st.get("title", "")
    if st.get("page") != "chat" or not title_matches(title, to):
        raise RuntimeError(f"send aborted: expected recipient {to!r}, actual chat title {title!r}; 已中止未发送")
    group = _is_group_title(title)
    pre = self._vjx(s, _INPUT_Q + "只输出JSON {\"input_text\":\"...\",\"quote_bar\":true/false,\"quote_text\":\"...\"}", 300)
    if _input_only(pre) or pre.get("quote_bar"):
        self.log(f"leftover draft {pre}; clearing")
        if not _clear_draft(self):
            raise RuntimeError("could not clear a leftover draft; 未发送")
    if mentions and not group:
        raise OpsError("MEMBER_NOT_FOUND", "mention", "mentions are only possible in group chats")
    try:
        if quote:
            self.send_step = "quote"
            _apply_quote(self, to, quote, group)
        if not quote:
            self.tap(500, 2265); time.sleep(0.8)
        for nk in mentions:
            self._progress("mention", nickname=nk)
            self.send_step = "mention"
            _insert_mention(self, nk, _dup_ok=_dry == 'dup')
        self.send_step = "compose"
        if not self.type_text(text):
            raise RuntimeError("type_text failed")
        time.sleep(1)
        orig, small = self.screenshot("ext_typed.png")
        st = self.page_state(small)
        if st.get("page") != "chat" or not title_matches(st.get("title", ""), to):
            raise RuntimeError(f"send aborted: title changed to {st.get('title')!r}; 未发送")
        ichk = self._vjx(small, _INPUT_Q + "只输出JSON {\"input_text\":\"...\",\"quote_bar\":true/false,\"quote_text\":\"...\"}", 500)
        self.log(f"pre-send check: {ichk}")
        sq = lambda x: re.sub(r"[\s\u2005]+", "", str(x or ""))
        expect = "".join("@" + n for n in mentions) + text
        # 2026-10-25.3 (jobs 810382662b53/0ea96efbe416): a long draft expands the input box and its
        # expand icon was read as a quote bar. Only require the quote bar when a quote was armed.
        if sq(strip_emoji(_input_only(ichk))) != sq(strip_emoji(expect)) or (bool(quote) and not ichk.get("quote_bar")):
            raise RuntimeError(f"pre-send check failed ({ichk}); 未发送")
        btn = _green_button(self, orig)
        if not btn:
            raise RuntimeError("send button not visible; 未发送")
    except Exception:
        _clear_draft(self); raise
    if _dry:
        _clear_draft(self); return {"dry": True, "button": btn, "screenshot": orig}
    self.send_tapped = True; self.send_step = "confirm"
    self.tap(*btn); time.sleep(2)
    orig, small = self.screenshot("ext_sent.png")
    chk = self._vjx(small, f"看这张微信聊天截图最下面那条右侧绿色气泡(刚发出的消息)。照抄它的文字; 如果它下方紧贴一个灰色引用小框, 照抄引用框文字, 否则填空。只输出JSON {{\"found\":true/false,\"text\":\"...\",\"quote\":\"...\"}}", 800)
    self.log(f"sent check: {chk}")
    _ns = lambda v: re.sub(r"\s+", "", str(v or ""))
    ok = chk.get("found") and _ns(text)[:12] in _ns(chk.get("text"))
    if quote:
        ok = ok and _ns(quote["text"])[:8] in _ns(chk.get("quote"))
    if not ok:
        raise OpsError("SEND_FAILED", "verify", f"send not confirmed on screen: {chk}")
    self.back()   # hide the keyboard so follow-up steps see the normal input row
    return {"screenshot": orig, "verified": chk, "group": group}

Ops.send_text_ext = send_text_ext
Ops._clear_draft = _clear_draft


def _vjx(self, small, prompt, max_tokens=500):
    # coordinate prompts sometimes reason past the budget (job aa10c042a087)
    last = None
    for budget in (max(int(max_tokens), 3000), 4000):
        try:
            return self.vision_json(small, prompt, budget)
        except RuntimeError as e:
            last = e
            self.log(f"vjx retry after: {str(e)[:120]}")
    raise last
Ops._vjx = _vjx

def _ctxj(self, point, small, ctx, local):
    """.12 context points: remote first when routed, else/fallback local"""
    import ts_route, os as _os
    if ts_route.route_for(point) != "ts":
        return local()
    job = _os.path.basename(self.workdir.rstrip("/"))
    try:
        tmo = float(ts_route._cfg().get("judge_timeout_s", 3))
    except Exception:
        tmo = 3.0
    o, c, ms, why = ts_route.remote_ctx(point, small, ctx, tmo)
    if o is not None:
        self.log(f"judge[{point}] remote {ms}ms conf={c}: {o}")
        ts_route.log(job, point, "ts", o, c, ms, False, "", None, small)
        return o
    self.log(f"judge[{point}] fallback to local ({why}, {ms}ms)")
    t0 = time.time(); r = local()
    ts_route.log(job, point, "ts", r, c, ms, True, why, int((time.time() - t0) * 1000), small)
    return r
Ops._ctxj = _ctxj

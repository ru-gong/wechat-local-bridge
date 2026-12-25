"""2026-10-26.17: article links for link cards in ONE allowed private chat.

Only used by read_messages when with_links=true. The public endpoint accepts
with_links only for conversations listed in config.json "links_allowed_conversations"; collect_links() re-checks the name itself
(allow_any is for the offline test harness only, never reachable over HTTP).
Never guesses: a link is returned only when this copy action provably wrote
the clipboard (pre-copy sentinel) and the value is a valid article URL;
otherwise url=None, link_status="待确认".
"""
import os, re, time, uuid, difflib, hashlib, subprocess
import wechat_ops
from wechat_ops import run, adb, title_matches, strip_emoji

import settings
PENDING = "待确认"
OK = "ok"
MAX_CARDS = 40
_URL_RE = re.compile(r"https?://mp\.weixin\.qq\.com[^\s\"<>]+")


def _valid_url(u):
    """Same acceptance rules as the search path: https://mp.weixin.qq.com/s?__biz&mid&idx or /s/<id>."""
    from urllib.parse import urlparse, parse_qs
    if not u:
        return None
    u = str(u).strip().strip('<>"\'').rstrip('。.,;；)）')
    try:
        pr = urlparse(u)
    except Exception:
        return None
    if pr.scheme != "https" or pr.netloc != "mp.weixin.qq.com":
        return None
    if pr.path == "/s":
        qs = parse_qs(pr.query)
        if qs.get("__biz") and qs.get("mid") and qs.get("idx") and re.fullmatch(r"\d+", qs["mid"][0]) and re.fullmatch(r"\d+", qs["idx"][0]):
            return u
        return None
    if re.fullmatch(r"/s/[A-Za-z0-9_-]{10,}", pr.path):
        return u
    return None


def chat_allowed(name):
    if not isinstance(name, str):
        return False
    n = strip_emoji(name).strip()
    return any(n == strip_emoji(a).strip() for a in settings.links_allowed_conversations())


def _norm(s):
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", str(s or "")).lower()


def _similar(a, b):
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    if len(a) >= 6 and len(b) >= 6 and (a in b or b in a):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def _area_hash(ops, name):
    o, s = ops.screenshot(name)
    c = o.replace(".png", "_area.png")
    run(f"sips --cropToHeightWidth 1700 1080 --cropOffset 300 0 '{o}' --out '{c}' >/dev/null 2>&1")
    return o, s, hashlib.md5(open(c if os.path.exists(c) else o, "rb").read()).hexdigest()


def _in_chat(ops, conversation, tag):
    o, s = ops.screenshot(f"links_chk_{tag}.png")
    st = ops.page_state(s)
    return st.get("page") == "chat" and title_matches(st.get("title", ""), conversation), st


def _return_to_chat(ops, conversation, tag):
    for i in range(3):
        ok, st = _in_chat(ops, conversation, f"{tag}_{i}")
        if ok:
            return True
        ops.back(); time.sleep(0.8)
    ok, _ = _in_chat(ops, conversation, f"{tag}_final")
    return ok


_CARD_PROMPT = ("微信聊天截图。列出所有文章/链接分享卡片(有标题、来源名的卡片气泡)和气泡里蓝色的 mp.weixin.qq.com 链接文字; "
    "小程序、视频号、文件、图片、语音、普通文字不算; 被屏幕上下边缘截掉一半以上的不列。"
    f"{wechat_ops.NORM_HINT}。输出JSON {{\"cards\":[{{\"title\":\"卡片标题或链接文字\",\"source\":\"来源名或空\",\"x\":0,\"y\":0}}]}}, x,y为卡片或链接文字中心; 没有则 {{\"cards\":[]}}。")


def _locate_cards(ops, small):
    obj = None; err = None
    for _ in range(2):   # each vision_json call already tries twice; raise if still unparsable (caller marks incomplete)
        try:
            obj = ops.vision_json(small, _CARD_PROMPT, 3000); break
        except Exception as e:
            err = e
    if obj is None:
        raise err
    cards = obj.get("cards") if isinstance(obj, dict) else obj
    out = []
    for c in cards or []:
        if not isinstance(c, dict):
            continue
        try:
            x = float(c.get("x")); y = float(c.get("y"))
        except Exception:
            continue
        if not (0 < x < 1000 and 120 < y < 920):   # keep clear of the title bar and the input bar
            continue
        out.append({"title": str(c.get("title") or "").strip(), "source": str(c.get("source") or "").strip(), "x": x, "y": y})
    return out


def _copy_link(ops, tag):
    """Open-article state assumed. Returns (url|None, steps)."""
    nonce = f"adbwx-link-sentinel-{uuid.uuid4().hex}"
    subprocess.run(["pbcopy"], input=nonce.encode(), check=False)
    steps = {"menu_opened": False, "copy_item_found": False, "copy_tapped": False,
             "clipboard_written_after_copy": False, "url_valid": False}
    for t in range(2):
        ops.tap(1010, 165); time.sleep(1.2)
        o2, s2 = ops.screenshot(f"links_{tag}_menu{t}.png")
        steps["menu_opened"] = True
        loc = ops.find_copy_link(o2, s2, f"links_{tag}_m{t}")   # .20: located + verified, never a fixed coordinate
        steps["copy_locate"] = loc.get("reason") or "ok"
        if loc.get("found"):
            steps["copy_item_found"] = True; break
        ops.back(); time.sleep(1)
    if not steps["copy_item_found"]:
        return None, steps
    ops.tap(loc["x"], loc["y"]); steps["copy_tapped"] = True
    pb = nonce
    for _ in range(6):
        time.sleep(1)
        rc, pb = run("pbpaste 2>/dev/null")
        if (pb or "") != nonce:
            break
    steps["clipboard_written_after_copy"] = bool(pb) and pb != nonce
    if not steps["clipboard_written_after_copy"]:
        return None, steps
    m = _URL_RE.search(pb or "")
    url = _valid_url(m.group(0) if m else (pb or "").strip())
    steps["url_valid"] = bool(url)
    return url, steps


def collect_links(ops, conversation, max_screens=10, allow_any=False):
    """Chat must already be open. Scans from the newest end upwards, opens each
    card once, copies its link, returns to the chat. Returns a list of cards."""
    if not allow_any and not chat_allowed(conversation):
        raise wechat_ops.OpsError("LINKS_NOT_ALLOWED", "links", "with_links is restricted to one conversation")
    cards = []
    ops._progress("read_links", conversation=conversation)
    ok, st = _in_chat(ops, conversation, "start")
    if not ok:
        ops.log(f"links: not in chat {conversation!r} (state={st}); reopening")
        oc = ops.open_conversation(conversation)
        ok, st = _in_chat(ops, conversation, "reopen")
        if not ok:
            ops.log("links: could not confirm the chat; no cards opened")
            return cards, {"complete": False, "reason": "chat not confirmed"}
    # newest end first
    last = None; same = 0
    for _ in range(60):
        ops.swipe_small(270, 950, 270, 200, ms=150); time.sleep(0.4)
        _, _, h = _area_hash(ops, "links_seek.png")
        if h == last:
            same += 1
            if same >= 2: break
        else:
            same = 0
        last = h
    complete = True; reason = ""; prev_h = None
    for scr in range(max_screens):
        o, s, h = _area_hash(ops, f"links_scr{scr}.png")
        if prev_h is not None and h == prev_h:
            reason = "reached start"; break
        prev_h = h
        try:
            found = _locate_cards(ops, s)
        except Exception as e:
            ops.log(f"links: card locate failed on screen {scr}: {e}")
            found = []; complete = False; reason = "card locate failed on a screen"
        ops.log(f"links: screen {scr} cards={[c['title'][:30] for c in found]}")
        # bottom-most first; skip titles already handled (cards overlap between screens)
        for c in sorted(found, key=lambda c: -c["y"]):
            if any(_similar(c["title"], d["title"]) and c["title"] for d in cards):
                continue
            if len(cards) >= MAX_CARDS:
                complete = False; reason = "card cap"; break
            rec = {"title": c["title"], "source": c["source"], "url": None, "link_status": PENDING, "screen": scr}
            cards.append(rec)
            try:
                direct = bool(_URL_RE.search(c["title"]) or "mp.weixin" in c["title"])
                opened = False; status = "not_opened"; ver = {}
                for k, dy in enumerate((0, -25, 25, -50)):
                    ops.tap_small(c["x"], max(130, min(915, c["y"] + dy)))
                    for w in range(3):
                        time.sleep(1.5)
                        ao, asml = ops.screenshot(f"links_c{len(cards)}_t{k}_{w}.png")
                        st = ops.page_state(asml)
                        if not (st.get("page") == "chat" and title_matches(st.get("title", ""), conversation)):
                            opened = True; break
                    if opened:
                        break
                rec["tap_attempts"] = k + 1
                if opened:
                    time.sleep(1.5)
                    ao, asml = ops.screenshot(f"links_c{len(cards)}_open.png")
                    status, ver = ops._verify_article_bounded(asml)
                rec["verify"] = status
                if status == "confirmed_article":
                    url, steps = _copy_link(ops, f"c{len(cards)}")
                    rec["copy_steps"] = steps
                    if ver.get("title"): rec["page_title"] = ver.get("title")
                    if not rec["source"] and ver.get("source"): rec["source"] = ver.get("source")
                    # the opened page must be THIS card: never attribute a neighbour's link
                    if url and direct:
                        a_, b_ = _norm(c["title"]).replace("https", "", 1), _norm(url).replace("https", "", 1)
                        n = min(len(a_), len(b_), 30)
                        same = n >= 15 and difflib.SequenceMatcher(None, a_[:n], b_[:n]).ratio() >= 0.85
                    else:
                        same = bool(url) and bool(ver.get("title")) and _similar(ver.get("title"), c["title"])
                    rec["identity_checked"] = same
                    if url and same:
                        rec["url"] = url; rec["link_status"] = OK
                ops.log(f"links: card {len(cards)} {rec['title'][:40]!r} opened={opened} verify={status} -> {rec['link_status']} {rec['url']}")
            except Exception as e:
                rec["error"] = f"{type(e).__name__}: {e}"[:200]; rec["url"] = None; rec["link_status"] = PENDING
                ops.log(f"links: card {len(cards)} failed: {rec['error']}")
            if not _return_to_chat(ops, conversation, f"c{len(cards)}"):
                complete = False; reason = "could not return to chat"
                ops.log("links: could not confirm return to chat; stopping")
                return cards, {"complete": complete, "reason": reason}
        if reason == "card cap":
            break
        ops.swipe_small(270, 380, 270, 800); time.sleep(0.6)
    adb("shell am broadcast -a ADB_CLEAR_TEXT")   # keep the input box clean
    return cards, {"complete": complete, "reason": reason or "screens scanned"}


def attach(read_result, cards):
    """Adds url/link_status to link-like messages, plus a links list. Mutates read_result."""
    msgs = read_result.get("messages") or []
    used = set(); unattached_pending = 0
    for m in msgs:
        t = m.get("type")
        if t in ("time", "system", "voice", "image"):
            continue
        tx = str(m.get("text") or "")
        hit = None
        for i, c in enumerate(cards):
            if i in used:
                continue
            if c["title"] and (_similar(c["title"], tx) or (c.get("page_title") and _similar(c["page_title"], tx))):
                hit = i; break
        if hit is not None:
            used.add(hit); c = cards[hit]
            m["url"] = c["url"]; m["link_status"] = c["link_status"]
        elif t == "other" or "mp.weixin.qq.com" in tx:
            m["url"] = None; m["link_status"] = PENDING
            unattached_pending += 1
    read_result["links"] = [{"title": c.get("page_title") or c["title"], "account": c.get("source") or "",
                             "url": c["url"], "link_status": c["link_status"], "matched": i in used}
                            for i, c in enumerate(cards)]
    read_result["links_pending"] = pending_count(msgs, read_result["links"], unattached_pending)
    return read_result


def pending_count(messages, links, unattached_pending=0):
    """2026-10-30.20 links_pending: link items in this result still 待确认.
    = messages with link_status 待确认 + unmatched 待确认 cards not already
    represented by an unattached 待确认 message. 0 <=> nothing is 待确认."""
    msg_p = sum(1 for m in messages or [] if m.get("link_status") == PENDING)
    card_p = sum(1 for c in links or [] if c.get("link_status") == PENDING and not c.get("matched"))
    return msg_p + max(0, card_p - int(unattached_pending or 0))

"""2026-11-09.11 (internal): structured reading of the WeChat UI.

.11: the former pilot group now also reads here (its former exclusion is lifted, see read_chat);
sender_unknown items are kept and flagged uncertain; date_anchors in the
established physical_section_capture_date_v1 shape are produced for group chats.

The phone exposes WeChat's view structure while the preinstalled select-to-speak
style service of com.xiaomi.aicr is enabled (owner approved: always on).
This module reads chats, opens article cards to read their full text and copy
their links.  Every anomaly raises Unavailable so the caller falls back to the
unchanged visual path.  View ids are obfuscated and may change on upgrade, so
nothing here depends on WeChat's native resource ids; only on structure,
geometry, content descriptions and the article page's own HTML ids.
Never referenced in public docs.
"""
import os, re, time, json, hashlib, subprocess, shlex, datetime, difflib
import xml.etree.ElementTree as ET

import settings
SERIAL = settings.adb_serial()  # env ADB_SERIAL > config.json "adb_serial" > "" (adb default device)
PKG = "com.tencent.mm"
SVC = "com.xiaomi.aicr/com.google.android.accessibility.selecttospeak.SelectToSpeakService"
ENV = {**os.environ, "PATH": os.path.expanduser("~/bin:~/tools/platform-tools:") + os.environ.get("PATH", "")}


class Unavailable(Exception):
    pass


def _sh(args, timeout=30):
    r = subprocess.run(["adb"] + settings.adb_selector_args() + list(args), capture_output=True, timeout=timeout, env=ENV)
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


# ---------------------------------------------------------------- service switch
def ensure_service(log=None):
    """Make sure the approved service is enabled; append, never overwrite other entries."""
    out = {"ok": False, "changed": False}
    try:
        rc, cur, _ = _sh(["shell", "settings get secure enabled_accessibility_services"])
        if rc != 0:
            out["error"] = "settings read failed"; return out
        cur = cur.strip()
        parts = [p for p in cur.split(":") if p and p != "null"]
        if SVC not in parts:
            parts.append(SVC)
            _sh(["shell", "settings put secure enabled_accessibility_services " + shlex.quote(":".join(parts))])
            out["changed"] = True
        rc, en, _ = _sh(["shell", "settings get secure accessibility_enabled"])
        if en.strip() != "1":
            _sh(["shell", "settings put secure accessibility_enabled 1"]); out["changed"] = True
        rc, cur2, _ = _sh(["shell", "settings get secure enabled_accessibility_services"])
        rc, en2, _ = _sh(["shell", "settings get secure accessibility_enabled"])
        out["ok"] = SVC in cur2.strip().split(":") and en2.strip() == "1"
        out["entries"] = len([p for p in cur2.strip().split(":") if p and p != "null"])
        if out["changed"]:
            time.sleep(1.0)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"[:200]
    if log:
        log(f"struct: service ensure {out}")
    return out


# ---------------------------------------------------------------- dump + parse
class N:
    __slots__ = ("cls", "rid", "text", "desc", "b", "click", "long", "kids", "parent", "pkg")

    def __init__(self, e, parent):
        g = e.get
        self.cls = (g("class") or "").split(".")[-1]
        self.rid = (g("resource-id") or "").split("/")[-1]
        self.text = (g("text") or "")
        self.desc = (g("content-desc") or "")
        nums = [int(x) for x in re.findall(r"-?\d+", g("bounds") or "")]
        self.b = tuple(nums) if len(nums) == 4 else (0, 0, 0, 0)
        self.click = g("clickable") == "true"
        self.long = g("long-clickable") == "true"
        self.pkg = g("package") or ""
        self.kids = []
        self.parent = parent

    @property
    def x1(self): return self.b[0]
    @property
    def y1(self): return self.b[1]
    @property
    def x2(self): return self.b[2]
    @property
    def y2(self): return self.b[3]
    @property
    def cx(self): return (self.b[0] + self.b[2]) // 2
    @property
    def cy(self): return (self.b[1] + self.b[3]) // 2

    def iter(self):
        yield self
        for k in self.kids:
            yield from k.iter()

    def has_text_desc(self):
        return any(k.text.strip() for k in self.iter() if k is not self)


def parse_xml(xml):
    root = ET.fromstring(xml)
    def build(e, parent):
        n = N(e, parent)
        for c in e:
            if c.tag == "node":
                n.kids.append(build(c, n))
        return n
    top = N(root, None)
    for c in root:
        if c.tag == "node":
            top.kids.append(build(c, top))
    return top


def dump(workdir, tag, tries=3):
    """-> (xml_text, root). Raises Unavailable when nothing usable comes back."""
    d = os.path.join(workdir, "struct"); os.makedirs(d, exist_ok=True)
    last = ""
    for i in range(tries):
        try:
            rc, out, err = _sh(["exec-out", "uiautomator dump /data/local/tmp/wxsd.xml >/dev/null 2>&1; cat /data/local/tmp/wxsd.xml; rm -f /data/local/tmp/wxsd.xml"], timeout=45)
        except subprocess.TimeoutExpired:
            last = "timeout"; continue
        s = out.find("<?xml")
        if s >= 0 and "</hierarchy>" in out:
            x = out[s:out.rfind("</hierarchy>") + len("</hierarchy>")]
            try:
                root = parse_xml(x)
            except ET.ParseError as e:
                last = f"parse {e}"; time.sleep(0.5); continue
            p = os.path.join(d, f"{tag}.xml")
            with open(p, "w") as f:
                f.write(x)
            return x, root
        last = (err or out)[-200:]
        time.sleep(0.6)
    raise Unavailable(f"dump failed: {last}")


def mm_nodes(root):
    return [n for n in root.iter() if n.pkg == PKG]


# ---------------------------------------------------------------- chat screens
TIME_RE = re.compile(r"^(?:(?:\d{4}年)?\d{1,2}月\d{1,2}日\s*)?(?:昨天|前天|星期[一二三四五六日天]|周[一二三四五六日天])?\s*(?:凌晨|早上|上午|中午|下午|晚上|傍晚)?\s*\d{1,2}:\d{2}$")
SIZE_RE = re.compile(r"^\d+(?:\.\d+)?\s*(?:B|K|KB|M|MB|G|GB)$", re.I)
VOICE_RE = re.compile(r"^语音\s*(\d+)\s*秒")
PILL_RE = re.compile(r"\d+\s*条新消息")


def _clean(s):
    return (s or "").replace("\u2005", " ").replace("\xa0", " ").strip()


def find_chat_list(root):
    best = None
    for n in mm_nodes(root):
        if n.cls in ("RecyclerView", "ListView") and n.x2 - n.x1 >= 900 and n.y2 - n.y1 >= 800:
            if best is None or (n.y2 - n.y1) > (best.y2 - best.y1):
                best = n
    return best


def chat_page(root):
    """-> dict(rv, items, input, pill) or None when this is not a chat page."""
    rv = find_chat_list(root)
    if rv is None:
        return None
    has_input = any(n.cls == "EditText" and n.y1 >= rv.y2 - 20 for n in mm_nodes(root))
    if not has_input:
        return None
    pill = any(PILL_RE.search(n.text or "") or PILL_RE.search(n.desc or "") for n in mm_nodes(root))
    items = [parse_item(k, rv) for k in rv.kids]
    return {"rv": rv.b, "items": [i for i in items if i is not None], "pill": pill}


def _desc_avatar(n):
    return n.cls == "ImageView" and n.desc.endswith("头像") and len(n.desc) > 2


def parse_item(it, rv):
    L, T, R, B = rv.b
    b = it.b
    if b[3] - b[1] <= 0:
        return None
    nodes = list(it.iter())
    rec = {"b": b, "clip_top": b[1] <= T + 1, "clip_bot": b[3] >= B - 1, "kind": None,
           "time": None, "side": None, "name": None, "avatar": None, "text": None, "quote": None,
           "duration": None, "file": None, "file_size": None, "card_title": None, "card_digest": None,
           "card_account": None, "image": False, "other": None, "box": None, "tap": None, "voice_box": None}
    used = set()
    clipped = rec["clip_top"] or rec["clip_bot"]
    # time divider: centred short text matching a time format
    for n in nodes:
        t = _clean(n.text)
        if t and TIME_RE.match(t) and abs(n.cx - 540) < 140 and (n.x2 - n.x1) < 700 and not n.long:
            rec["time"] = t; used.add(id(n)); break
    av = next((n for n in nodes if _desc_avatar(n)), None)
    if av is not None:
        rec["avatar"] = av.desc[:-2]
        rec["side"] = "left" if av.cx < 540 else "right"
        for n in av.parent.iter() if av.parent is not None and (av.parent.x2 - av.parent.x1) < 200 else av.iter():
            used.add(id(n))
    content = [n for n in nodes if id(n) not in used and n is not it]
    texts = [n for n in content if _clean(n.text)]
    voice = next((n for n in content if VOICE_RE.match(n.desc or "")), None)
    img = next((n for n in content if (n.desc or "").strip() in ("图片", "视频", "动画表情", "表情") and (n.click or n.long)), None)
    bubble_txt = next((n for n in texts if n.long and n.cls in ("TextView", "EditText")), None)
    kind = None
    if voice is not None:
        kind = "voice"
        m = VOICE_RE.match(voice.desc)
        dur = next((_clean(n.text) for n in texts if re.match(r'^\d+\s*"$', _clean(n.text))), None)
        rec["duration"] = dur or (m.group(1) + '"')
        rec["voice_box"] = voice.b
        rec["box"] = voice.b
    elif bubble_txt is not None and av is None and abs(bubble_txt.cx - 540) <= 20 and \
            ((bubble_txt.x1 >= 200 and bubble_txt.x2 <= 880) or (not clipped and bubble_txt.x1 >= 40 and bubble_txt.x2 <= 1040)) \
            and bubble_txt.y1 > T + 1 and bubble_txt.y2 < B - 1:
        # .11: a wide (two-line) notice is centred too; when the whole item is visible and it
        # has no avatar it cannot be a chat bubble (those always carry the sender's avatar)
        # centred notice (e.g. "x invited y to the group"): never a chat bubble, which is anchored to one side
        kind = "system"
        rec["text"] = _clean(bubble_txt.text)
        rec["box"] = bubble_txt.b
    elif bubble_txt is not None:
        kind = "text"
        rec["text"] = _clean(bubble_txt.text)
        rec["box"] = bubble_txt.b
    elif img is not None:
        d = img.desc.strip()
        kind = "image" if d == "图片" else "other"
        if kind == "other":
            rec["other"] = f"[{d}]"
        rec["image"] = kind == "image"
        rec["box"] = img.b
    # sender name (group): a short non-long-clickable text above the bubble on the left side
    if rec["side"] == "left" and kind is not None and rec["box"] is not None:
        for n in texts:
            if n is bubble_txt or n.long:
                continue
            if n.y1 < rec["box"][1] and (n.y2 - n.y1) < 130 and n.x1 < rec["box"][0] + 140:
                rec["name"] = _clean(n.text); used.add(id(n)); break
    # quote: a text below the bubble shaped "name：text"
    if kind in ("text", "image", "voice") and rec["box"] is not None:
        for n in texts:
            if n is bubble_txt or id(n) in used:
                continue
            t = _clean(n.text)
            if n.y1 >= rec["box"][3] - 6 and re.match(r"^[^：:\n]{1,40}[：:]", t):
                rec["quote"] = re.sub(r"^([^：:\n]{1,40}?)\s*[：:]\s*", r"\1: ", t, count=1)
                used.add(id(n))
                qm = re.fullmatch(r"([^：:\n]{1,40}?): ", rec["quote"])
                if qm:
                    # .11: the quoted message is media; its kind is only in the quote box description
                    for k in content:
                        dm = re.fullmatch(r"([^：:\n]{1,40}?)\s*[：:]\s*,\s*(图片|视频|动画表情|表情|语音|文件)", (k.desc or "").strip())
                        if dm and dm.group(1) == qm.group(1) and k.y1 >= rec["box"][3] - 6:
                            rec["quote"] = f"{qm.group(1)}: [{dm.group(2)}]"; break
                break
    if kind is None:
        rest = [n for n in texts if id(n) not in used]
        if rec["side"] == "left" and rest:
            top = min(rest, key=lambda n: n.y1)
            others = [n for n in rest if n is not top]
            if (_clean(top.text) == rec["avatar"] and (not others or top.y2 <= min(n.y1 for n in others) + 20)) or \
               (others and (top.y2 - top.y1) < 130 and top.y2 <= min(n.y1 for n in others) + 20 and not top.click is False and abs(top.x1 - av.x2) < 25):
                # .11: + 20 px like the branch above (a group nickname box overlaps the card by 2 px)
                rec["name"] = _clean(top.text); used.add(id(top)); rest = others
        size = next((n for n in rest if SIZE_RE.match(_clean(n.text))), None)
        if size is not None and len(rest) >= 2:
            kind = "file"
            others = [n for n in rest if n is not size]
            nm = min(others, key=lambda n: n.y1)
            rec["file"] = _clean(nm.text); rec["file_size"] = _clean(size.text)
            rec["box"] = _union([nm.b, size.b])
        elif rest and av is None and not clipped and all(abs(n.cx - 540) < 160 for n in rest):
            kind = "system"
            rec["text"] = " ".join(_clean(n.text) for n in sorted(rest, key=lambda n: (n.y1, n.x1)))
            rec["box"] = _union([n.b for n in rest])
        elif rest and (av is not None or not clipped):
            # card: title on top, optional digest, account at the bottom next to a small icon
            rest = sorted(rest, key=lambda n: (n.y1, n.x1))
            title = rest[0]
            acct = None
            if len(rest) >= 2:
                last = rest[-1]
                icon = any(k.cls == "ImageView" and abs(k.cy - last.cy) < 25 and 0 <= last.x1 - k.x2 < 40 for k in content)
                if icon and (last.y2 - last.y1) < 70:
                    acct = last
            mid = [n for n in rest[1:] if n is not acct]
            kind = "card"
            rec["card_title"] = _clean(title.text)
            rec["card_digest"] = " ".join(_clean(n.text) for n in mid) or None
            rec["card_account"] = _clean(acct.text) if acct is not None else None
            rec["box"] = _union([n.b for n in rest])
            rec["tap"] = (title.cx, title.cy, title.b)
    if kind is None:
        if rec["time"] and not content_has_more(content):
            kind = "time_only"
        else:
            kind = "unknown"
            descs = [n.desc.strip() for n in content if n.desc.strip()]
            if descs:
                rec["other"] = " ".join(descs)[:200]
    rec["kind"] = kind
    if rec["side"] is None and kind in ("text", "image", "voice", "file", "card") and rec["box"] is not None:
        bx = rec["box"]
        if bx[0] < 200 and bx[2] < 1000:
            rec["side"] = "left"
        elif bx[2] > 880 and bx[0] > 120:
            rec["side"] = "right"
    return rec


def content_has_more(content):
    return any(_clean(n.text) or (n.desc or "").strip() for n in content)


def _union(bs):
    bs = [b for b in bs if b]
    if not bs:
        return None
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))


def sig(r):
    return (r["kind"], r["side"], r["text"], r["quote"], r["duration"], r["file"], r["card_title"], r["card_account"], r["image"], r["other"], r["time"], r["name"])


def complete(r):
    return not r["clip_top"] and not r["clip_bot"]


def compatible(a, b):
    if a["kind"] in ("unknown", "time_only") or b["kind"] in ("unknown", "time_only"):
        return True
    if a["kind"] != b["kind"]:
        return False
    for k in ("text", "quote", "duration", "file", "card_title", "card_account", "time", "name", "side"):
        if a[k] is not None and b[k] is not None and a[k] != b[k]:
            return False
    return True


def screen_key(page):
    return tuple((sig(r), r["b"]) for r in page["items"])


def align(newer, older):
    """dy such that an item at y in `newer` is at y+dy in `older` (dy > 0 after scrolling to older)."""
    L, T, R, B = newer["rv"]
    votes = {}
    for n in newer["items"]:
        if not complete(n) or n["kind"] in ("unknown", "time_only"):
            continue
        for o in older["items"]:
            if complete(o) and sig(o) == sig(n):
                dy = o["b"][1] - n["b"][1]
                if dy > 0 and o["b"][3] - o["b"][1] == n["b"][3] - n["b"][1]:
                    votes[dy] = votes.get(dy, 0) + 1
    # an item cut by a screen edge still has a reliable opposite edge and its full text/title:
    # anchor on that edge (top for items cut at the bottom of `older`, bottom for items cut at the top of `newer`)
    anchored = {}
    def ident(r):
        return r["text"] or r["card_title"] or r["file"]
    for n in newer["items"]:
        for o in older["items"]:
            if n["kind"] != o["kind"] or n["kind"] in ("unknown", "time_only") or not ident(n) or ident(n) != ident(o) or not compatible(n, o):
                continue
            if complete(n) and o["clip_bot"] and not o["clip_top"]:
                dy = o["b"][1] - n["b"][1]
            elif complete(o) and n["clip_top"] and not n["clip_bot"]:
                dy = o["b"][3] - n["b"][3]
            else:
                continue
            if dy > 0:
                anchored[dy] = anchored.get(dy, 0) + 1
                votes.setdefault(dy, 0)
    passing = []
    for dy in sorted(votes):
        bad = 0; good = anchored.get(dy, 0)
        for n in newer["items"]:
            if not complete(n):
                continue
            y1, y2 = n["b"][1] + dy, n["b"][3] + dy
            if y1 >= T + 2 and y2 <= B - 2:
                hit = [o for o in older["items"] if complete(o) and abs(o["b"][1] - y1) <= 3 and abs(o["b"][3] - y2) <= 3]
                if hit and sig(hit[0]) == sig(n):
                    good += 1
                elif hit and n["kind"] in ("unknown", "time_only") and compatible(hit[0], n):
                    good += 1
                else:
                    bad += 1
        for o in older["items"]:
            if not complete(o):
                continue
            y1, y2 = o["b"][1] - dy, o["b"][3] - dy
            if y1 >= T + 2 and y2 <= B - 2:
                hit = [n for n in newer["items"] if complete(n) and abs(n["b"][1] - y1) <= 3 and abs(n["b"][3] - y2) <= 3]
                if not (hit and (sig(hit[0]) == sig(o) or compatible(hit[0], o))):
                    bad += 1
        if bad == 0 and good >= 1:
            passing.append((good, dy))
    if not passing:
        raise Unavailable(f"align: no consistent shift (votes={votes})")
    passing.sort(reverse=True)
    if len(passing) > 1 and passing[0][0] == passing[1][0]:
        raise Unavailable(f"align: ambiguous shift {passing[:3]}")
    return passing[0][1]


class Doc:
    """Items in a frame anchored at the first (newest) screen: doc_y = screen_y + off."""

    def __init__(self):
        self.entries = []   # dict(top, bot, top_ok, bot_ok, obs=[(screen, rec)], rec)

    def add(self, screen_idx, page, off, shots=None):
        new = 0
        for r in page["items"]:
            top, bot = r["b"][1] + off, r["b"][3] + off
            hit = None
            for e in self.entries:
                if r["clip_top"] is False and e["top_ok"] and abs(e["top"] - top) <= 4:
                    hit = e
                elif r["clip_bot"] is False and e["bot_ok"] and abs(e["bot"] - bot) <= 4:
                    hit = e
                elif min(e["bot"], bot) - max(e["top"], top) > 20 and compatible(e["rec"], r):
                    hit = e
                if hit is not None:
                    break
            if hit is None:
                e = {"top": top, "bot": bot, "top_ok": not r["clip_top"], "bot_ok": not r["clip_bot"],
                     "obs": [(screen_idx, r, off)], "rec": dict(r)}
                self.entries.append(e); new += 1
                continue
            if not compatible(hit["rec"], r) and complete(r) and complete(hit["rec"]):
                raise Unavailable(f"doc: conflicting observations at {top}..{bot}")
            hit["obs"].append((screen_idx, r, off))
            if not r["clip_top"]:
                hit["top"], hit["top_ok"] = top, True
            if not r["clip_bot"]:
                hit["bot"], hit["bot_ok"] = bot, True
            if complete(r) and not complete(hit["rec"]):
                hit["rec"] = dict(r)
            elif not complete(hit["rec"]):
                merged = dict(hit["rec"])
                for k, v in r.items():
                    if merged.get(k) in (None, False) and v not in (None, False):
                        merged[k] = v
                if merged["kind"] in ("unknown", "time_only", "system", "card") and r["kind"] in ("text", "image", "voice", "file"):
                    merged["kind"] = r["kind"]
                hit["rec"] = merged
        self.entries.sort(key=lambda e: e["bot"])
        return new

    def best_obs(self, e):
        full = [o for o in e["obs"] if complete(o[1])]
        return (full or e["obs"])[0]


# ---------------------------------------------------------------- time helpers
WEEK = "一二三四五六日"


def absolute_time(label, now=None):
    """WeChat time-divider text -> 'YYYY-MM-DD HH:MM' (Beijing) or None."""
    if not label:
        return None
    now = now or datetime.datetime.now()
    s = label.strip()
    m = re.search(r"(凌晨|早上|上午|中午|下午|晚上|傍晚)?\s*(\d{1,2}):(\d{2})$", s)
    if not m:
        return None
    hh, mm = int(m.group(2)), int(m.group(3))
    if m.group(1) in ("下午", "晚上", "傍晚") and hh < 12:
        hh += 12
    if m.group(1) == "中午" and hh < 11:
        hh += 12
    head = s[:m.start()].strip()
    d = now.date()
    try:
        if not head:
            pass
        elif head == "昨天":
            d = d - datetime.timedelta(days=1)
        elif head == "前天":
            d = d - datetime.timedelta(days=2)
        elif re.fullmatch(r"(星期|周)[一二三四五六日天]", head):
            w = WEEK.index(head[-1].replace("天", "日"))
            back = (d.weekday() - w) % 7 or 7
            d = d - datetime.timedelta(days=back)
        else:
            m2 = re.fullmatch(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日", head)
            if not m2:
                return None
            y = int(m2.group(1)) if m2.group(1) else d.year
            dd = datetime.date(y, int(m2.group(2)), int(m2.group(3)))
            if not m2.group(1) and dd > d:
                dd = datetime.date(y - 1, dd.month, dd.day)
            d = dd
        return f"{d.isoformat()} {hh:02d}:{mm:02d}"
    except Exception:
        return None


def norm_publish_time(s):
    m = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{2})", s or "")
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d} {int(m.group(4)):02d}:{m.group(5)}"
    m = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", s or "")
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return (s or "").strip() or None


# ---------------------------------------------------------------- chat read
def _swipe(x1, y1, x2, y2, ms):
    _sh(["shell", f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}"])


def _page(ops, tag, need_chat=True, tries=3):
    last = None
    for i in range(tries):
        x, root = dump(ops.workdir, f"{tag}" if i == 0 else f"{tag}_r{i}")
        pg = chat_page(root)
        if pg is not None and (pg["items"] or not need_chat):
            pg["_xml_sha256"] = hashlib.sha256(x.encode("utf-8")).hexdigest()
            return pg, root
        last = pg
        time.sleep(0.8)
    if last is None:
        raise Unavailable(f"{tag}: not a readable chat page")
    raise Unavailable(f"{tag}: chat page has no items")


STEP = 700          # device px per older drag (viewport ~1978 px -> ~50% overlap)


def _seek_newest(ops, tag):
    """Fling toward newest until two consecutive structures are identical."""
    prev = None; same = 0
    for i in range(25):
        _swipe(540, 1900, 540, 400, 150); time.sleep(0.7)
        pg, _ = _page(ops, f"{tag}_{i}")
        k = screen_key(pg)
        if k == prev:
            same += 1
            if same >= 1:
                return pg
        else:
            same = 0
        prev = k
    raise Unavailable("seek newest: never stable")


# Group conversations using the inventory reader come from config.json "inventory_read_conversations".
SENDER_UNREAD = "发送人未识别"


def _sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _digest(v):
    return hashlib.sha256(json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _date_anchors(ops, out, srcs, pages, caps):
    """Date-level provenance in the established physical_section_capture_date_v1
    shape: only when the governing time divider and the message itself were both
    seen whole on ONE capture whose interval is known. Anything else -> no anchor."""
    import message_date_anchor as dates
    job = os.path.basename(os.path.normpath(ops.workdir))
    res = {}
    gov = None  # index of the governing time item
    for i, m in enumerate(out):
        if m["type"] == "time":
            gov = i; continue
        if m["type"] != "text" or gov is None or out[gov]["text"] != m.get("time_section"):
            continue
        if not dates.eligible(m):
            continue
        em, et = srcs[i], srcs[gov]
        for scr in sorted(caps):
            pg = pages.get(scr, (None, 0))[0]
            if pg is None:
                continue
            mo = [o[1] for o in em["obs"] if o[0] == scr and complete(o[1])]
            to = [o[1] for o in et["obs"] if o[0] == scr and complete(o[1])]
            if len(mo) != 1 or len(to) != 1 or not to[0].get("time") or to[0]["time"] != m["time_section"]:
                continue
            items = pg["items"]
            bi = [k for k, r in enumerate(items) if r is mo[0]]
            gi = [k for k, r in enumerate(items) if r is to[0]]
            if len(bi) != 1 or len(gi) != 1 or gi[0] > bi[0]:
                continue
            if any(r.get("time") for r in items[gi[0] + 1:bi[0] + 1] if r is not to[0]):
                continue   # another divider between marker and body on this capture
            cap = caps[scr]
            try:
                if _sha_file(cap["full"]) != cap["full_sha256"] or _sha_file(cap["small"]) != cap["small_sha256"]:
                    continue
            except OSError:
                continue
            interval = {"started_epoch": cap["started"], "finished_epoch": cap["finished"],
                        "small_sha256": cap["small_sha256"], "full_sha256": cap["full_sha256"]}
            physical = {"screen": scr, "parent_id": _digest(["entry", em["top"], em["bot"], sig(mo[0])]),
                        "body_slot": f"B{bi[0]:02d}", "marker_slot": f"G{gi[0]:02d}",
                        "manifest_sha256": pg["_xml_sha256"], "body_response_sha256": pg["_xml_sha256"],
                        "marker_response_sha256": pg["_xml_sha256"],
                        "body_identity_sha256": _digest([sig(mo[0]), list(mo[0]["b"])]),
                        "marker_identity_sha256": _digest([to[0]["time"], list(to[0]["b"])]),
                        "full_sha256": cap["full_sha256"], "small_sha256": cap["small_sha256"]}
            try:
                a = dates.make(m, job, i, interval, physical, allow_absolute=True)
            except ValueError:
                a = None
            if a is not None:
                res[str(i)] = a
            break
    if res:
        dates.validate_map(res, out, job)
    return res


def read_chat(ops, conversation, limit, transcribe_voice):
    """Same result shape as the visual reader. Raises Unavailable for any anomaly
    (caller then runs the visual reader unchanged)."""
    import wechat_ops as W
    t0 = time.time()
    svc = ensure_service(ops.log)
    if not svc.get("ok"):
        raise Unavailable(f"service not enabled: {svc}")
    limit = max(1, min(int(limit), 200))
    ops._progress("read_open_conversation", conversation=conversation)
    oc = ops.open_conversation(conversation) or {}
    title = str((oc.get("state") or {}).get("title") or "")
    if not title:
        try: title = str(ops.page_state(ops.screenshot("title.png")[1]).get("title") or "")
        except Exception: title = ""
    group = bool(re.search(r"[（(]\d+[)）]\s*$", title))
    # .11: the former pilot group is no longer excluded. Its dedicated reader existed for
    # (1) exact page identity, (2) verbatim numbers/date words, (3) a governing time
    # divider above the oldest returned message, (4) date_anchors, (5) never guessing
    # senders.  Here: (1) opening verifies the title and every later screen must
    # align with the previous one (no jump to another chat goes unnoticed); for
    # PILOT the title is verified again after the last screen; (2) text is taken
    # verbatim from the page; (3) satisfied() below; (4) _date_anchors(); (5) an
    # unreadable sender is kept as sender_unknown + uncertain.  Any anomaly still
    # raises Unavailable and the dedicated reader runs unchanged.
    pilot = group and conversation in settings.inventory_read_conversations()
    ops.log(f"struct read: title={title!r} group={group}")
    ops._progress("read_extract_bottom", conversation=conversation)
    _page(ops, "s_open")                       # structure must be present before we move anything
    pg = _seek_newest(ops, "s_seek")
    if pg["pill"]:
        ops._ensure_no_new_msg_banner(conversation, tag="s_banner0")
        pg = _seek_newest(ops, "s_seek2")
        if pg["pill"]:
            raise Unavailable("new-message pill persists")
    doc = Doc(); shots = {}; caps = {}
    c_start = time.time()
    pg, _ = _page(ops, "s_scr0")
    orig, small = ops.screenshot("s_scr0.png"); shots[0] = orig
    pg_check, _ = _page(ops, "s_scr0b")
    if screen_key(pg_check) != screen_key(pg):
        raise Unavailable("newest screen not stable across the capture")
    caps[0] = {"started": c_start, "finished": time.time(), "full": orig, "small": small,
               "full_sha256": _sha_file(orig), "small_sha256": _sha_file(small)}
    doc.add(0, pg, 0)
    pages = {0: (pg, 0)}
    first_page = pg
    off = 0; scr = 0; reached_top = False; extra = 0
    max_screens = min(70, 8 + limit // 2)
    prev = pg

    def real_entries():
        return [e for e in doc.entries if e["rec"]["kind"] not in ("system", "time_only", "unknown") and any(complete(o[1]) for o in e["obs"])]

    def satisfied():
        reals = real_entries()
        if len(reals) < limit:
            return False
        first = reals[-limit]
        # want the time divider that governs the oldest returned message
        for e in doc.entries:
            if e["bot"] > first["bot"]:
                break
            if e["rec"]["time"]:
                return True
        return False

    while scr < max_screens:
        if satisfied():
            break
        if len(real_entries()) >= limit:
            extra += 1
            if extra > 3:
                break
        ops._progress("read_scroll_older", screens=scr, collected=len(doc.entries))
        _swipe(540, 1206 - STEP // 2, 540, 1206 + STEP // 2, 1400); time.sleep(0.8)
        c_start = time.time()
        cur, _ = _page(ops, f"s_scr{scr + 1}")
        if cur["pill"]:
            raise Unavailable("new-message pill appeared during older scroll")
        if screen_key(cur) == screen_key(prev):
            time.sleep(1.2)
            _swipe(540, 1206 - STEP // 2, 540, 1206 + STEP // 2, 1400); time.sleep(1.0)
            c_start = time.time()
            cur2, _ = _page(ops, f"s_scr{scr + 1}_top")
            if screen_key(cur2) == screen_key(prev):
                reached_top = True; ops.log(f"struct read: screen {scr + 1} unchanged twice -> top"); break
            cur = cur2
        dy = align(prev, cur)
        scr += 1
        off -= dy
        o2, s2 = ops.screenshot(f"s_scr{scr}.png"); shots[scr] = o2
        chk, _ = _page(ops, f"s_scr{scr}_chk")
        if screen_key(chk) != screen_key(cur):
            raise Unavailable(f"screen {scr} moved during capture")
        caps[scr] = {"started": c_start, "finished": time.time(), "full": o2, "small": s2,
                     "full_sha256": _sha_file(o2), "small_sha256": _sha_file(s2)}
        n_new = doc.add(scr, cur, off)
        pages[scr] = (cur, off)
        ops.log(f"struct read: screen {scr} dy={dy} items={len(cur['items'])} new={n_new} total={len(doc.entries)}")
        prev = cur
    # every surviving entry must have been seen whole at least once, except edge cases at the very top
    entries = list(doc.entries)
    if not reached_top:
        # fragments cut by the top edge of the oldest screen and never seen whole lie outside the window
        while entries and not any(complete(o[1]) for o in entries[0]["obs"]) and all(o[1]["clip_top"] for o in entries[0]["obs"]):
            entries.pop(0)
    # build ordered output (same item shape as the visual reader)
    out = []; srcs = []
    cur_t = ""; shared_n = None; sep_i = None
    flat = []
    for e in entries:
        r = e["rec"]
        if r["time"]:
            flat.append(("time", e, r["time"]))
        if r["kind"] != "time_only":
            flat.append(("msg", e, None))
    for i, (what, e, tval) in enumerate(flat):
        r = e["rec"]
        if what == "time":
            cur_t = tval
            item = {"type": "time", "sender": "", "time_section": cur_t, "text": tval}
            out.append(item); srcs.append(e); continue
        k = r["kind"]
        if k == "system":
            item = {"type": "system", "sender": "", "time_section": cur_t, "text": r["text"] or ""}
            mm = re.search(r"以上为分享的\s*(\d+)\s*条聊天记录", item["text"])
            if mm:
                shared_n = int(mm.group(1)); sep_i = len(out)
            out.append(item); srcs.append(e); continue
        if r["side"] == "right":
            sender = "me"
        elif group:
            sender = r["name"] or r["avatar"] or ""
        else:
            sender = "other"
        item = {"type": None, "sender": sender, "time_section": cur_t}
        if group and r["side"] == "left" and not sender:
            # never guessed: the message is kept, its sender is reported as unknown
            item["sender_unknown"] = True
            item["uncertain"] = True
            item["uncertain_parts"] = [SENDER_UNREAD]
        if r["quote"]:
            item["quote"] = r["quote"]
        if k == "text":
            item["type"] = "text"; item["text"] = r["text"] or ""
        elif k == "voice":
            item.update(type="voice", label="[语音]", duration_text=r["duration"] or "", text="", transcribed=False)
        elif k == "image":
            item.update(type="image", label="[图片]", text="", described=False)
        elif k == "file":
            item.update(type="file", label=f"[文件:{r['file']}]", text=r["file"] or "")
            if r.get("file_size"): item["file_size"] = r["file_size"]
        elif k == "card":
            parts = [r["card_title"] or "", r["card_digest"] or "", r["card_account"] or ""]
            item.update(type="other", text=" ".join(p for p in parts if p))
            item["card_title"] = r["card_title"] or ""
            if r["card_digest"]: item["card_digest"] = r["card_digest"]
            if r["card_account"]: item["card_account"] = r["card_account"]
        else:
            item.update(type="other", text=r.get("other") or r.get("text") or "")
        out.append(item); srcs.append(e)
    if sep_i is not None:
        for j, it in enumerate(out):
            if it["type"] != "time":
                it["shared_history"] = j < sep_i
    # trim to the last `limit` real messages
    real_idx = [i for i, m in enumerate(out) if m["type"] not in ("time", "system")]
    if len(real_idx) > limit:
        cut = real_idx[-limit]
        # keep the governing time divider directly above the cut when it exists
        if cut > 0 and out[cut - 1]["type"] == "time":
            cut -= 1
        out = out[cut:]; srcs = srcs[cut:]
    for e in srcs:
        if e["rec"]["kind"] == "unknown":
            raise Unavailable(f"unresolved item at {e['top']}..{e['bot']}: {e['rec'].get('other')}")
    # voices / images on the newest screen, like the visual reader
    newest = [i for i, e in enumerate(srcs) if out[i]["type"] in ("voice", "image") and any(o[0] == 0 and complete(o[1]) for o in e["obs"])]
    voice_idx = [i for i in newest if out[i]["type"] == "voice"]
    if transcribe_voice and voice_idx:
        ops._progress("read_transcribe_voice")
        for i in voice_idx[-3:]:
            _transcribe(ops, out[i], srcs[i])
    ops._progress("read_describe_images")
    desc_idx = [i for i in newest if out[i]["type"] == "image"][-2:]
    for i in desc_idx:
        _describe_image(ops, out[i], srcs[i], shots)
    # other images: readable text inside the picture (same contract as the visual reader)
    for i in [i for i, m in enumerate(out) if m["type"] == "image" and i not in desc_idx][-10:]:
        _image_text(ops, out[i], srcs[i], shots)
    ev = _save_evidence(ops, out, srcs, shots)
    vm = [m for m in out if m["type"] == "voice"]
    att = [m for m in vm if m.get("voice_status")]
    vsum = {"found": len(vm), "attempted": len(att), "transcribed": len([m for m in vm if m.get("transcribed")]),
            "failed": len([m for m in att if not m.get("transcribed")]), "scope": "returned_messages"}
    if len(att) < len(vm):
        vsum["not_attempted_reason"] = ("transcribe_voice=false" if not transcribe_voice
            else "only voices on the newest screen (max 3) are played; older ones are identified only")
    vproc = {"scope": "newest_screen_processed", "found": len(voice_idx), "attempted": len(att),
             "transcribed": len([m for m in att if m.get("transcribed")]), "failed": len([m for m in att if not m.get("transcribed")]),
             "not_returned": 0}
    for i, m in enumerate(out):
        m["_struct"] = {"entry_top": srcs[i]["top"], "entry_bot": srcs[i]["bot"]}
        if m["type"] == "text":
            # text is taken verbatim from the page, so digits and date words are exact as shown
            if re.search(r"\d", m.get("text") or ""):
                m["numbers_checked"] = True
            try:
                dw = ([re.sub(r"\s+", "", x) for x in type(ops)._PARENT_DATE_RE.findall(m.get("text") or "")]
                      if pilot else type(ops).date_words(m.get("text")))
                if dw:
                    m["date_checked"] = True
            except Exception:
                pass
    if pilot:
        # same exact title rule as opening, on the final capture of this read
        try:
            st = ops.page_state(ops.screenshot("s_title_final.png")[1])
        except Exception as ex:
            raise Unavailable(f"final title check unavailable: {type(ex).__name__}")
        if st.get("page") != "chat" or not W.title_matches(st.get("title"), conversation):
            raise Unavailable(f"final title check failed: page={st.get('page')!r}")
    anchors = {}
    if group:
        try:
            anchors = _date_anchors(ops, out, srcs, pages, caps)
        except Exception as ex:
            ops.log(f"struct date anchors omitted: {type(ex).__name__}: {ex}"); anchors = {}
    ops.log(f"struct read done in {time.time() - t0:.1f}s screens={scr + 1} reached_top={reached_top} items={len(out)} date_anchors={len(anchors)}")
    return {"is_group": group, "shared_count": shared_n, "reached_top": reached_top, "screens": scr + 1,
            "evidence_saved": ev, "evidence_retention_days": W.EVIDENCE_RETENTION_DAYS,
            "conversation": conversation, "extraction_attempts": [], "voice_summary": vsum, "voice_processing": vproc,
            "count": len([m for m in out if m["type"] not in ("time", "system")]), "messages": out,
            "_read_mode": "structured", "_read_seconds": round(time.time() - t0, 1),
            **({"date_anchors": anchors} if anchors else {}),
            "note": "structured read; count excludes time/system markers"}


def _box_dict(b, pad=6):
    x1, y1, x2, y2 = b
    x1 = max(0, x1 - pad); y1 = max(0, y1 - pad); x2 = min(1080, x2 + pad); y2 = min(2400, y2 + pad)
    return {"x": x1, "y": y1, "width": max(1, x2 - x1), "height": max(1, y2 - y1)}


def _full_obs(e):
    for o in e["obs"]:
        if complete(o[1]):
            return o
    return e["obs"][0]


def _content_box(r):
    b = r.get("box")
    if not b:
        return None
    if r.get("quote"):
        # quote box sits under the bubble inside the item
        return (min(b[0], r["b"][0] + 150 if r["side"] == "right" else b[0]), b[1], b[2], r["b"][3] - 4)
    return b


def _save_evidence(ops, out, srcs, shots):
    import wechat_ops as W
    d = os.path.join(ops.workdir, "evidence"); n = 0
    os.makedirs(d, exist_ok=True)
    for i, (item, e) in enumerate(zip(out, srcs)):
        if item["type"] in ("time", "system"):
            continue
        scr, r, off = _full_obs(e)
        b = _content_box(r)
        src = shots.get(scr)
        if not b or not src or not complete(r):
            item["evidence_unavailable_reason"] = "bubble_not_fully_visible"
            continue
        box = _box_dict(b)
        f = os.path.join(d, f"{i}.png")
        W.run(f"sips --cropToHeightWidth {box['height']} {box['width']} --cropOffset {box['y']} {box['x']} '{src}' --out '{f}' >/dev/null 2>&1")
        if os.path.exists(f):
            item["_evidence"] = {"file": f"evidence/{i}.png", "view": scr, **box, "includes_quote": bool(r.get("quote")),
                                 "view_width": 1080, "view_height": 2400}
            n += 1
    return n


def _describe_image(ops, item, e, shots):
    scr, r, off = _full_obs(e)
    if scr != 0 or not complete(r) or not r.get("box"):
        return
    try:
        crop = ops._crop_dev(shots[0], _box_dict(r["box"], pad=0), f"s_image_body_{e['top']}", scale=1)
        if not crop:
            return
        obj = ops.vision_json(crop, "这是一条图片或表情消息的气泡原图。只描述本图可见内容，不补充聊天上下文、发送人、时间、其他消息；看不清保留未知。只输出JSON {\"description\":\"图片内容\"}。", 500)
        desc = str((obj or {}).get("description") or "").strip()
        if desc:
            item["text"] = desc; item["description"] = desc; item["described"] = True
    except Exception as ex:
        ops.log(f"struct image description unavailable: {type(ex).__name__}")


def _image_text(ops, item, e, shots):
    scr, r, off = _full_obs(e)
    if not complete(r) or not r.get("box") or scr not in shots:
        return
    try:
        crop = ops._crop_dev(shots[scr], _box_dict(r["box"], pad=0), f"s_image_text_{scr}_{r['b'][1]}", scale=1)
        if not crop:
            return
        obj = ops.vision_json(crop, "这是一条聊天图片消息的原图裁剪。逐字照抄图中能看清的文字(不补全、不猜、不翻译)；没有可读文字就输出空字符串。只输出JSON {\"text\":\"图中文字\"}。", 600)
        raw = (obj or {}).get("text") or ""
        if isinstance(raw, list):   # .11: some answers list the lines; keep them verbatim, one per line
            raw = "\n".join(str(x) for x in raw)
        txt = str(raw).strip()
        if txt:
            item["text"] = txt
    except Exception as ex:
        ops.log(f"struct image text unavailable: {type(ex).__name__}")


def _transcribe(ops, item, e):
    scr, r, off = _full_obs(e)
    vs = {"transcribed": False, "stage": "locate", "reason": "", "attempts": []}
    item["voice_status"] = vs
    if scr != 0 or not r.get("voice_box"):
        vs["reason"] = "voice bubble not fully visible on the newest screen"; return
    b = r["voice_box"]
    x, y = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
    att = {"tap": [x, y], "locate": "structure"}
    vs["attempts"].append(att); vs["stage"] = "capture"
    try:
        cap = subprocess.run(["bash", settings.voice_capture_script(), "--duration", "12", "--tap", str(x), str(y)],
                             capture_output=True, text=True, timeout=240)
        outp = cap.stdout or ""
        att["rc"] = cap.returncode
        md = re.search(r"out_dir=(\S+)", outp)
        att["capture_dir"] = md.group(1) if md else None
        tfile = os.path.join(att["capture_dir"], "transcript.txt") if att["capture_dir"] else ""
        if cap.returncode == 0 and tfile and os.path.exists(tfile):
            txt = open(tfile).read().strip()
            if txt:
                item["text"] = txt; item["transcribed"] = True; item["transcript_text"] = txt
                vs.update(transcribed=True, stage="done", reason="")
            else:
                att["error"] = "empty transcript"; vs["stage"] = "transcribe"
        else:
            att["error"] = "capture silent (tap did not start playback)" if ("静音" in outp or "silent" in outp) else f"capture failed rc={cap.returncode}"
    except Exception as ex:
        att["error"] = f"{type(ex).__name__}: {ex}"[:200]
    ops.wake_unlock()
    if not vs["transcribed"]:
        vs["reason"] = att.get("error") or "not transcribed"


# ---------------------------------------------------------------- article pages
AD_IDS = {"ad_container", "js_ad_area", "js_bottom_ad_area", "js_inner_ad_area", "js_sponsor_ad_area"}
BODY_TOP, BODY_BOT = 228, 2214


def _find_rid(root, rid):
    for n in mm_nodes(root):
        if n.rid == rid:
            return n
    return None


def article_page(root):
    """-> None (no web page), {"web": True, "article": False} or the article view."""
    web = next((n for n in mm_nodes(root) if n.cls == "WebView"), None)
    if web is None:
        return None
    body = _find_rid(root, "js_content")
    title = _find_rid(root, "activity-name")
    if body is None and title is None:
        return {"web": True, "article": False}
    meta = {}
    if title is not None and _clean(title.text):
        meta["title"] = _clean(title.text)
    for n in mm_nodes(root):
        t = _clean(n.text)
        if not t:
            continue
        if n.rid.startswith("js_author_name"):
            meta.setdefault("author", t)
        elif n.rid == "js_name":
            meta.setdefault("account", t)
        elif n.rid == "publish_time":
            meta.setdefault("publish_time_text", t)
    follow = _find_rid(root, "js_wx_follow_nickname")
    if follow is not None and (follow.desc or "").strip():
        meta.setdefault("account_bar", follow.desc.strip())
    leaves = []
    if body is not None:
        def walk(n, in_ad):
            ad = in_ad or n.rid in AD_IDS or n.rid in ("feedbackTag", "feedbackTagContainer")
            if ad:
                return
            t = (n.text or "").strip("\n").strip()
            if n.cls == "Image":
                d = (n.desc or "").strip()
                alt = d if d and d != "图片" and not re.fullmatch(r"[0-9a-f?=&_.\-]{16,}", d) else ""
                leaves.append({"kind": "img", "t": alt, "b": n.b})
                return
            if n.rid == "video" or t == "无法播放媒体。":
                leaves.append({"kind": "video", "t": "", "b": n.b}); return
            if t and not n.has_text_desc():
                leaves.append({"kind": "text", "t": t.replace("\xa0", " "), "b": n.b})
                return
            for k in n.kids:
                walk(k, ad)
        walk(body, False)
        for i, l in enumerate(leaves):
            l["dom"] = i
    # nodes outside the viewport may be reported with an empty box: keep them only as the DOM list
    all_leaves = leaves
    leaves = [l for l in all_leaves if l["b"][3] > l["b"][1] and l["b"][2] > l["b"][0]]
    return {"web": True, "article": True, "meta": meta, "leaves": leaves, "dom_leaves": all_leaves,
            "dom_hidden": len(all_leaves) - len(leaves),
            "body_b": body.b if body is not None else None,
            "has_title": title is not None and title.y2 > title.y1}


def _akey(l):
    return (l["kind"], l["t"], l["b"][0], l["b"][2])


def _expected_left(a, dy):
    return [x for x in a if x["kind"] == "text" and x["b"][1] > 2 and x["b"][3] < 2398
            and BODY_TOP + 5 < x["b"][1] - dy and x["b"][3] - dy < BODY_BOT - 5]


def align_article(a, b, est=None):
    """dy so that y in screen b == y - dy in screen a (content moved up by dy).
    With `est`, a stretch without any text (e.g. one tall picture) is bridged by
    the estimated shift, but only when no text of `a` should still be visible."""
    r = _align_article(a, b)
    if r is not None or est is None:
        return r
    lo, hi = int(est * 0.85), int(est * 1.15)
    if not _expected_left(a, lo) and not _expected_left(a, hi) and \
            not any(_akey(x) == _akey(y) for x in a for y in b if x["kind"] == "text"):
        return -int(est)          # negative marks an estimated bridge
    return None


def _align_article(a, b):
    votes = {}
    for x in a:
        if x["kind"] != "text" or not (x["b"][1] > 2 and x["b"][3] < 2398):
            continue
        for y in b:
            if _akey(x) == _akey(y) and y["b"][1] > 2 and y["b"][3] < 2398 and abs((x["b"][3] - x["b"][1]) - (y["b"][3] - y["b"][1])) <= 2:
                d = x["b"][1] - y["b"][1]
                if 50 <= d <= 2300:
                    votes[d] = votes.get(d, 0) + 1
    if not votes:
        return None
    best = max(votes, key=lambda d: (sum(c for k, c in votes.items() if abs(k - d) <= 2), -abs(d - STEP_A)))
    support = sum(c for k, c in votes.items() if abs(k - best) <= 2)
    # consistency: fully-visible nodes of a expected inside b must exist there
    miss = 0; exp = 0
    for x in a:
        if x["kind"] != "text" or not (x["b"][1] > 2 and x["b"][3] < 2398):
            continue
        y1 = x["b"][1] - best
        if BODY_TOP + 5 < y1 and x["b"][3] - best < BODY_BOT - 5:
            exp += 1
            if not any(_akey(x) == _akey(y) and abs(y["b"][1] - y1) <= 3 for y in b):
                miss += 1
    if miss > max(1, exp // 10) or (support < 2 and exp > 2):
        return None
    return best


STEP_A = 1100


def _median(v):
    v = sorted(v)
    return v[len(v) // 2]


def _layout_paragraphs(nodes):
    """nodes: dicts with kind,t,x1,x2,y1,y2 (document coordinates) -> list of markdown blocks."""
    nodes = sorted(nodes, key=lambda n: (n["y1"], n["x1"]))
    blocks = []
    # table rows: >=2 horizontally disjoint text nodes on the same line
    rows = []
    for n in nodes:
        if n["kind"] != "text":
            rows.append([n]); continue
        if rows and rows[-1][0]["kind"] == "text" and abs((rows[-1][0]["y1"] + rows[-1][0]["y2"]) / 2 - (n["y1"] + n["y2"]) / 2) <= 10 and \
                all(n["x1"] >= m["x2"] - 4 or n["x2"] <= m["x1"] + 4 for m in rows[-1]):
            rows[-1].append(n)
        else:
            rows.append([n])
    i = 0
    tables = {}
    while i < len(rows):
        r = rows[i]
        if len(r) >= 2 and r[0]["kind"] == "text":
            j = i + 1
            xs = sorted(m["x1"] for m in r)
            while j < len(rows) and len(rows[j]) == len(r) and rows[j][0]["kind"] == "text" and \
                    all(abs(a - b) <= 25 for a, b in zip(xs, sorted(m["x1"] for m in rows[j]))):
                j += 1
            if j - i >= 2:
                tables[i] = j
                i = j; continue
        i += 1
    cur = None
    i = 0
    while i < len(rows):
        if i in tables:
            if cur: blocks.append(("p", cur)); cur = None
            trs = [[m["t"].replace("|", "\\|").replace("\n", " ") for m in sorted(rows[k], key=lambda m: m["x1"])] for k in range(i, tables[i])]
            md = "| " + " | ".join(trs[0]) + " |\n| " + " | ".join("---" for _ in trs[0]) + " |"
            for tr in trs[1:]:
                md += "\n| " + " | ".join(tr) + " |"
            blocks.append(("table", md)); i = tables[i]; continue
        for n in sorted(rows[i], key=lambda m: m["x1"]):
            if n["kind"] in ("img", "video"):
                if cur: blocks.append(("p", cur)); cur = None
                blocks.append((n["kind"], n["t"]))
                continue
            if cur and n["y1"] < cur[-1]["y2"] - 4:
                cur.append(n)
            else:
                if cur: blocks.append(("p", cur))
                cur = [n]
        i += 1
    if cur:
        blocks.append(("p", cur))
    out = []
    for kind, v in blocks:
        if kind == "table":
            out.append(("table", v)); continue
        if kind == "img":
            out.append(("img", f"[图: {v}]" if v else "[图]")); continue
        if kind == "video":
            out.append(("img", "[视频]")); continue
        v = sorted(v, key=lambda n: n.get("ord", (0, 0)))
        txt = ""
        for k, n in enumerate(v):
            if k and n["x1"] > v[k - 1]["x2"] + 15 and n["y1"] >= v[k - 1]["y1"] - 4 and n["y2"] <= v[k - 1]["y2"] + 4:
                txt += " "
            txt += n["t"]
        txt = re.sub(r"[ \t]+\n", "\n", txt).strip()
        if txt:
            out.append(("p", txt))
    md = []
    for kind, t in out:
        if kind != "p":
            if not (md and md[-1] == t and t.startswith("[图")):
                md.append(t)
            continue
        md.append(_md_para(t))
    return md


_NUM_HEAD = re.compile(r"^(?:[一二三四五六七八九十百]+[、.．]|第[一二三四五六七八九十0-9]+[章节部分篇]|\d{1,2}(?=[^\d.%])|Part\s*\d+)")


def _md_para(t):
    s = t.strip()
    if re.match(r"^[•●▪■◆·・]\s*", s):
        return "- " + re.sub(r"^[•●▪■◆·・]\s*", "", s)
    short = len(s) <= 40 and "\n" not in s
    endp = re.search(r"[。！？；，、：:.!?;,…」”）)]$", s)
    mathy = re.search(r"[=≈+/·_^<>]", s)
    if short and not endp and not mathy and re.search(r"[\u4e00-\u9fffA-Za-z]", s):
        if _NUM_HEAD.match(s):
            s2 = re.sub(r"^(\d{1,2})(?=[\u4e00-\u9fffA-Za-z])", r"\1 ", s)
            return "## " + s2
        if len(s) <= 24 and "，" not in s and "：" not in s and ":" not in s:
            return "### " + s
    return s


def _plain_len(md):
    s = re.sub(r"^#{2,3} |^- ", "", md, flags=re.M)
    s = re.sub(r"\[图(?:: [^\]]*)?\]|\[视频\]", "", s)
    s = re.sub(r"^\|[\s\-|]*\|$", "", s, flags=re.M)
    s = s.replace("|", "")
    return len(re.sub(r"\s+", "", s))


def read_article_open(ops, tag, max_screens=60, budget_s=420):
    """Article page already opened. Scroll from the top to the end of the body and
    assemble it. -> dict(status, meta, markdown, ...)."""
    t0 = time.time()
    res = {"article_status": "failed", "complete": False, "truncated": False, "status_reason": "", "screens": 0}
    pg = None
    for i in range(10):
        _, root = dump(ops.workdir, f"{tag}_w{i}")
        pg = article_page(root)
        if pg and pg.get("article") and (pg["leaves"] or pg.get("has_title")):
            break
        if pg is None and chat_page(root) is not None:
            res["status_reason"] = "not_opened"; return res
        time.sleep(1.0)
    if not pg or not pg.get("article"):
        res["status_reason"] = "not_an_article" if pg else "page_not_ready"; return res
    # the page remembers the last reading position: go to the very top first
    tries = 0
    while not pg.get("has_title") and tries < 15:
        _swipe(540, 700, 540, 2150, 120); time.sleep(0.6); tries += 1
        _, root = dump(ops.workdir, f"{tag}_top{tries}")
        pg = article_page(root) or pg
    if not pg.get("has_title"):
        res["status_reason"] = "top_not_reached"; return res
    meta = dict(pg["meta"])
    dom_ref = [l["t"] for l in pg.get("dom_leaves") or [] if l["kind"] == "text"] if pg.get("dom_hidden") else []
    doc = []; seen = {}
    off = 0; prev = pg["leaves"]; gaps = 0; end = False; last_sig = None

    def add(leaves, off):
        for l in leaves:
            edge = l["b"][1] <= 2 or l["b"][3] >= 2398
            if edge and not (l["b"][1] <= 2 and l["b"][3] >= 2398) and l["kind"] == "text":
                continue      # cut by the screen edge: seen whole on the neighbouring screen
            y1, y2 = l["b"][1] + off, l["b"][3] + off
            k = (l["kind"], l["t"], l["b"][0])
            dup = None
            for m in seen.get(k, []):
                if abs(m["y1"] - y1) <= 6 or (l["kind"] != "text" and abs(m["y2"] - y2) <= 6):
                    dup = m; break
                if l["b"][1] <= 2 or l["b"][3] >= 2398:
                    # clipped observation of an already known node
                    if min(m["y2"], y2) - max(m["y1"], y1) > 0:
                        dup = m; break
            full = 2 < l["b"][1] and l["b"][3] < 2398
            if dup is not None:
                if full and not dup["full"]:
                    dup.update(y1=y1, y2=y2, full=True)
                continue
            n = {"kind": l["kind"], "t": l["t"], "x1": l["b"][0], "x2": l["b"][2], "y1": y1, "y2": y2, "full": full,
                 "ord": (cur_screen[0], l.get("dom", 0))}
            seen.setdefault(k, []).append(n); doc.append(n)

    def body_end(p):
        bb = p.get("body_b")
        return bb is not None and bb[3] < 2390 and bb[3] > bb[1]

    cur_screen = [0]; dys = []; tall_run = [0]
    add(prev, 0); res["screens"] = 1
    if body_end(pg):
        end = True
    s = 0
    while not end and s < max_screens:
        if time.time() - t0 > budget_s:
            res["truncated"] = True; res["status_reason"] = "time_limit"; break
        _swipe(540, 1800, 540, 1800 - STEP_A, 1300); time.sleep(0.7)
        s += 1
        _, root = dump(ops.workdir, f"{tag}_s{s:02d}")
        p = article_page(root)
        if not p or not p.get("article"):
            res["status_reason"] = "page_lost"; break
        cur = p["leaves"]
        sigc = tuple(_akey(l) + (l["b"][1],) for l in cur)
        media_fill = bool(cur) and all(l["kind"] != "text" and l["b"][1] <= 2 and l["b"][3] >= 2398 for l in cur) and not body_end(p)
        if sigc == last_sig and media_fill and tall_run[0] < 8:
            # a picture taller than the screen looks identical while scrolling through it
            tall_run[0] += 1
        elif sigc == last_sig:
            # no movement: try once more; the bottom of the page must show the end of the body
            _swipe(540, 1800, 540, 1800 - STEP_A, 1300); time.sleep(1.0)
            _, root = dump(ops.workdir, f"{tag}_s{s:02d}r")
            p2 = article_page(root)
            if p2 and p2.get("article") and tuple(_akey(l) + (l["b"][1],) for l in p2["leaves"]) != last_sig:
                p = p2; cur = p["leaves"]; sigc = tuple(_akey(l) + (l["b"][1],) for l in cur)
            else:
                if body_end(p):
                    end = True
                else:
                    res["status_reason"] = "end_not_confirmed"
                break
        if not media_fill:
            tall_run[0] = 0
        last_sig = sigc
        dy = align_article(prev, cur, est=_median(dys) if dys else None)
        if dy is not None and dy < 0:
            dy = -dy; res["bridged"] = res.get("bridged", 0) + 1
        elif dy is not None:
            dys.append(dy)
        if dy is None:
            # step back half a screen and try once more
            _swipe(540, 1200, 540, 1200 + STEP_A // 2, 1000); time.sleep(0.7)
            _, root = dump(ops.workdir, f"{tag}_s{s:02d}b")
            p = article_page(root)
            cur = p["leaves"] if p and p.get("article") else []
            dy = align_article(prev, cur, est=_median(dys) if dys else None) if cur else None
            if dy is not None and dy < 0:
                dy = -dy; res["bridged"] = res.get("bridged", 0) + 1
            elif dy is not None:
                dys.append(dy)
            if dy is None:
                gaps += 1; res["status_reason"] = "gap_between_screens"; break
        off += dy
        cur_screen[0] = s
        add(cur, off); res["screens"] += 1
        prev = cur
        for k in ("author", "account", "publish_time_text"):
            if k not in meta and p["meta"].get(k):
                meta[k] = p["meta"][k]
        if body_end(p):
            end = True
    if not end and not res["status_reason"]:
        res["truncated"] = True; res["status_reason"] = "screen_limit"
    md = _layout_paragraphs([n for n in doc if n["t"] or n["kind"] != "text"])
    text = "\n\n".join(md)
    # cross-check: when the page also lists the off-screen part of the body, every text piece
    # of that list must be in the assembled text
    if dom_ref:
        have = _norm("".join(n["t"] for n in doc if n["kind"] == "text"))
        missing = [t for t in dom_ref if _norm(t) and _norm(t) not in have]
        res["dom_checked"] = len(dom_ref); res["dom_missing"] = len(missing)
        if missing:
            gaps += 1
            res["status_reason"] = res["status_reason"] or "gap_between_screens"
            res["dom_missing_sample"] = [m[:40] for m in missing[:5]]
    res.update(meta=meta, markdown=text, paragraph_count=len([b for b in md if not b.startswith("[图") and b != "[视频]"]),
               image_count=len([b for b in md if b.startswith("[图")]), char_count=_plain_len(text),
               read_seconds=round(time.time() - t0, 1))
    res["complete"] = bool(end and gaps == 0 and not res["truncated"])
    if res["complete"] and text:
        res["article_status"] = "ok"; res["status_reason"] = ""
    elif text:
        res["article_status"] = "partial"
    else:
        res["article_status"] = "failed"; res["status_reason"] = res["status_reason"] or "empty"
    return res


def copy_link_open(ops, tag):
    """Article page open. Copy its link through the page menu. -> (url|None, steps)."""
    import chat_links
    nonce = f"adbwx-link-sentinel-{os.urandom(8).hex()}"
    subprocess.run(["pbcopy"], input=nonce.encode(), check=False)
    steps = {"menu": None, "item": None}
    _, root = dump(ops.workdir, f"{tag}_pre")
    more = next((n for n in mm_nodes(root) if n.cls == "ImageView" and (n.desc or "").strip() in ("更多信息", "更多") and n.y2 < 300 and n.x1 > 800), None)
    if more is not None:
        ops.tap(more.cx, more.cy); steps["menu"] = "structure"
    else:
        ops.tap(1010, 165); steps["menu"] = "fixed"
    time.sleep(0.6)
    hit = None
    for k in range(3):
        _, root = dump(ops.workdir, f"{tag}_menu{k}")
        lab = next((n for n in mm_nodes(root) if _clean(n.text) == "复制链接"), None)
        if lab is not None and lab.x2 - lab.x1 >= 50 and lab.x2 <= 1075 and lab.x1 >= 5:
            node = lab
            while node.parent is not None and not node.click and node.parent.pkg == PKG and (node.parent.x2 - node.parent.x1) < 300:
                node = node.parent
            hit = (node.cx, node.cy) if node.click else (lab.cx, lab.y1 - 60)
            steps["item"] = "structure"; break
        if lab is not None:
            # partly off screen in the scrolling action row: scroll the row left once
            _swipe(900, lab.y1 - 60, 240, lab.y1 - 60, 450); time.sleep(0.9); continue
        if k == 0:
            time.sleep(0.8); continue
        break
    if hit is None:
        # visual locate as the backup (same verified locator as the visual path)
        o, sm = ops.screenshot(f"{tag}_menu_v.png")
        loc = ops.find_copy_link(o, sm, f"{tag}_v")
        if loc.get("found"):
            hit = (loc["x"], loc["y"]); steps["item"] = "visual"
    if hit is None:
        ops.back(); steps["item"] = "not_found"
        return None, steps
    ops.tap(*hit)
    pb = nonce
    for _ in range(6):
        time.sleep(1)
        rc, pb = run_local("pbpaste 2>/dev/null")
        if (pb or "") != nonce:
            break
    if not pb or pb == nonce:
        steps["clipboard"] = "unchanged"; return None, steps
    m = chat_links._URL_RE.search(pb or "")
    url = chat_links._valid_url(m.group(0) if m else (pb or "").strip())
    steps["valid"] = bool(url)
    return url, steps


def run_local(cmd):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=20)
    return r.returncode, (r.stdout or "").strip()


def back_to_chat(ops, tag, tries=3):
    for i in range(tries):
        ops.back()
        try:
            _, root = dump(ops.workdir, f"{tag}_back{i}")
        except Unavailable:
            continue
        pg = chat_page(root)
        if pg is not None and pg["items"]:
            return pg
    return None


# ---------------------------------------------------------------- cards: links and full text
def _norm(s):
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", str(s or "")).lower()


def _card_match(msg, r, structured):
    if structured:
        return _norm(msg.get("card_title")) == _norm(r["card_title"]) and \
            (not msg.get("card_account") or not r["card_account"] or _norm(msg.get("card_account")) == _norm(r["card_account"]))
    import chat_links
    return bool(r["card_title"]) and chat_links._similar(r["card_title"], msg.get("text") or "")


def wait_article(ops, tag, polls=10):
    for i in range(polls):
        time.sleep(1.0 if i else 1.5)
        try:
            _, root = dump(ops.workdir, f"{tag}_w{i}")
        except Unavailable:
            continue
        pg = article_page(root)
        if pg and pg.get("article") and (pg["leaves"] or pg.get("has_title")):
            return "article", pg
        if pg is None and chat_page(root) is not None and i >= 1:
            return "not_opened", None
    return ("not_an_article" if pg else "page_not_ready"), pg


def _shift(a, b):
    """signed shift of screen b relative to a (positive: b shows older content)."""
    if screen_key(a) == screen_key(b):
        return 0
    try:
        return align(a, b)
    except Unavailable:
        return -align(b, a)


def collect_cards(ops, conversation, res, want_text, want_link, budget_s=3600):
    """Opens every card message of `res` once (newest first): full text and/or link.
    -> dict(results={msg_index: {...}}, complete=bool, reason=str)."""
    t0 = time.time()
    msgs = res.get("messages") or []
    structured = res.get("_read_mode") == "structured"
    targets = [i for i, m in enumerate(msgs) if m.get("card_title")] if structured else \
              [i for i, m in enumerate(msgs) if m.get("type") == "other"]
    out = {"results": {}, "complete": True, "reason": "", "targets": len(targets)}
    if not targets:
        return out
    svc = ensure_service(ops.log)
    if not svc.get("ok"):
        raise Unavailable("service not enabled")
    ops._progress("read_cards", conversation=conversation, cards=len(targets))
    pg, _ = _page(ops, "c_start")
    pg = _seek_newest(ops, "c_seek")
    order = sorted(targets, reverse=True)
    done = set(); seen_pos = []; off = 0; n = 0
    max_screens = 12 + 2 * len(msgs)
    scr = 0; reached_top = False
    while scr < max_screens and len(done) < len(targets):
        if time.time() - t0 > budget_s:
            out["complete"] = False; out["reason"] = "time_limit"; break
        L, T, R, B = pg["rv"]
        cards = [r for r in pg["items"] if r["kind"] == "card" and complete(r) and r.get("tap") and T + 30 < r["tap"][1] < B - 30]
        moved = False
        for r in sorted(cards, key=lambda r: -r["b"][3]):
            pos = r["b"][3] + off
            if any(abs(pos - p) <= 6 for p in seen_pos):
                continue
            seen_pos.append(pos)
            cand = [i for i in order if i not in done and _card_match(msgs[i], r, structured)]
            if not cand:
                continue
            i = cand[0]; n += 1
            rec = {"url": None, "link_status": "待确认", "article": None, "title": r["card_title"], "account": r["card_account"] or ""}
            out["results"][i] = rec; done.add(i)
            ops._progress("read_cards", conversation=conversation, cards=len(targets), opened=n)
            status = "not_opened"; apg = None
            for attempt in range(2):
                ops.tap(r["tap"][0], r["tap"][1])
                status, apg = wait_article(ops, f"c{n}_{attempt}")
                if status != "not_opened":
                    break
            rec["open_status"] = status
            art = None
            if status == "article":
                if want_text:
                    art = read_article_open(ops, f"c{n}")
                else:
                    meta = dict(apg.get("meta") or {})
                    k = 0
                    while not apg.get("has_title") and k < 15:
                        _swipe(540, 700, 540, 2150, 120); time.sleep(0.6); k += 1
                        _, root = dump(ops.workdir, f"c{n}_top{k}")
                        apg = article_page(root) or apg
                        for kk, vv in (apg.get("meta") or {}).items():
                            meta.setdefault(kk, vv)
                    art = {"meta": meta, "article_status": "not_requested"}
                ptitle = (art.get("meta") or {}).get("title") or ""
                same = bool(ptitle) and (_norm(ptitle) == _norm(r["card_title"]) or difflib.SequenceMatcher(None, _norm(ptitle), _norm(r["card_title"])).ratio() >= 0.9)
                rec["identity_checked"] = same
                if not same:
                    art.update(article_status="failed", status_reason="card_page_mismatch", complete=False)
                if same and want_link:
                    try:
                        url, steps = copy_link_open(ops, f"c{n}_link")
                    except Exception as ex:
                        url, steps = None, {"error": f"{type(ex).__name__}"}
                    rec["copy_steps"] = steps
                    if url:
                        rec["url"] = url; rec["link_status"] = "ok"
            else:
                art = {"article_status": "failed", "status_reason": status, "complete": False}
            rec["article"] = art
            ops.log(f"struct cards: #{n} msg={i} {r['card_title'][:30]!r} open={status} text={art.get('article_status')} link={rec['link_status']}")
            if status != "not_opened":
                back = back_to_chat(ops, f"c{n}")
                if back is None:
                    out["complete"] = False; out["reason"] = "could_not_return_to_chat"
                    return out
                try:
                    d = _shift(pg, back)
                except Unavailable:
                    out["complete"] = False; out["reason"] = "chat_position_lost"
                    return out
                if d:
                    off -= d; pg = back; moved = True
                    break        # re-evaluate this screen with the new geometry
        if moved:
            continue
        if len(done) >= len(targets):
            break
        _swipe(540, 1206 - STEP // 2, 540, 1206 + STEP // 2, 1400); time.sleep(0.8)
        cur, _ = _page(ops, f"c_scr{scr + 1}")
        if screen_key(cur) == screen_key(pg):
            time.sleep(1.0)
            _swipe(540, 1206 - STEP // 2, 540, 1206 + STEP // 2, 1400); time.sleep(1.0)
            cur, _ = _page(ops, f"c_scr{scr + 1}_top")
            if screen_key(cur) == screen_key(pg):
                reached_top = True; break
        try:
            dy = align(pg, cur)
        except Unavailable as ex:
            out["complete"] = False; out["reason"] = "chat_alignment_lost"; break
        off -= dy; pg = cur; scr += 1
    if len(done) < len(targets) and not out["reason"]:
        out["complete"] = False; out["reason"] = "cards_not_all_found" + (" (reached start)" if reached_top else "")
    _sh(["shell", "am broadcast -a ADB_CLEAR_TEXT"])
    out["seconds"] = round(time.time() - t0, 1)
    return out


def article_public(conversation, msg_index, msg, rec, read_time=None):
    art = rec.get("article") or {}
    meta = art.get("meta") or {}
    title = meta.get("title") or rec.get("title") or msg.get("card_title") or ""
    account = meta.get("account") or meta.get("account_bar") or rec.get("account") or msg.get("card_account") or ""
    pub = norm_publish_time(meta.get("publish_time_text"))
    st = art.get("article_status") or "failed"
    o = {"message_index": msg_index,
         "article_key": hashlib.sha1(f"{account}|{title}|{pub or ''}".encode()).hexdigest()[:16],
         "conversation": conversation,
         "sent_time": absolute_time(msg.get("time_section"), read_time),
         "sent_time_text": msg.get("time_section") or "",
         "title": title, "account": account, "author": meta.get("author") or "",
         "publish_time": pub or "",
         "url": rec.get("url"), "link_status": "ok" if rec.get("url") else "待确认",
         "article_status": st, "complete": bool(art.get("complete")) and st == "ok",
         "truncated": bool(art.get("truncated")),
         "text": art.get("markdown") or "",
         "char_count": int(art.get("char_count") or 0), "paragraph_count": int(art.get("paragraph_count") or 0),
         "image_count": int(art.get("image_count") or 0), "image_texts": []}
    if st != "ok":
        o["status_reason"] = _REASON.get(art.get("status_reason") or "", "incomplete")
    if art.get("read_seconds") is not None:
        o["read_seconds"] = art["read_seconds"]
    return o


_REASON = {"time_limit": "time_limit", "screen_limit": "too_long", "gap_between_screens": "gap", "page_lost": "page_lost",
           "not_opened": "card_not_opened", "not_an_article": "not_an_article", "page_not_ready": "page_not_ready",
           "top_not_reached": "top_not_reached", "card_page_mismatch": "card_page_mismatch", "empty": "empty",
           "not_found": "card_not_found", "end_not_confirmed": "incomplete", "unavailable": "unavailable", "chat_position_lost": "chat_position_lost"}


def attach_links(res, info):
    """with_links semantics of chat_links.attach, from the structured card pass."""
    import chat_links
    PENDING = chat_links.PENDING
    msgs = res.get("messages") or []; links = []; unatt = 0
    for i, m in enumerate(msgs):
        t = m.get("type")
        if t in ("time", "system", "voice", "image"):
            continue
        rec = info["results"].get(i)
        if rec is not None:
            m["url"] = rec["url"]; m["link_status"] = "ok" if rec["url"] else PENDING
            meta = (rec.get("article") or {}).get("meta") or {}
            links.append({"title": meta.get("title") or rec["title"], "account": meta.get("account") or rec.get("account") or "",
                          "url": rec["url"], "link_status": m["link_status"], "matched": True})
            continue
        tx = str(m.get("text") or "")
        if "mp.weixin.qq.com" in tx:
            mm = chat_links._URL_RE.search(tx)
            u = chat_links._valid_url(mm.group(0)) if mm else None
            m["url"] = u; m["link_status"] = "ok" if u else PENDING
            if u:
                links.append({"title": u, "account": "", "url": u, "link_status": "ok", "matched": True})
            else:
                unatt += 1
        elif t == "other":
            m["url"] = None; m["link_status"] = PENDING; unatt += 1
    res["links"] = links
    res["links_pending"] = chat_links.pending_count(msgs, links, unatt)
    res["links_complete"] = bool(info.get("complete"))
    return res


def attach_articles(res, info, conversation, read_time=None):
    msgs = res.get("messages") or []
    structured = res.get("_read_mode") == "structured"
    results = (info or {}).get("results") or {}
    arts = []
    for i, m in enumerate(msgs):
        is_target = bool(m.get("card_title")) if structured else m.get("type") == "other"
        if not is_target:
            continue
        rec = results.get(i)
        if rec is None:
            reason = "unavailable" if info is None else ("card_not_found" if not (info or {}).get("reason") else _REASON.get(info["reason"], "card_not_found"))
            rec = {"article": {"article_status": "failed", "status_reason": reason}, "url": None,
                   "title": m.get("card_title") or "", "account": m.get("card_account") or ""}
        a = article_public(conversation, i, m, rec, read_time)
        m["article_status"] = a["article_status"]
        arts.append(a)
    res["articles"] = arts
    res["article_summary"] = {"requested": len(arts), "ok": len([a for a in arts if a["article_status"] == "ok"]),
                              "partial": len([a for a in arts if a["article_status"] == "partial"]),
                              "failed": len([a for a in arts if a["article_status"] == "failed"])}
    return res

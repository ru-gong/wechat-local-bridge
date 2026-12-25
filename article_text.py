"""Fetch a WeChat 公众号 article (mp.weixin.qq.com) and extract its text by
deterministic HTML parsing (2026-10-23). No vision/LLM involved."""
import re, time, html, json, threading, urllib.request, urllib.parse
from html.parser import HTMLParser

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/17.0 Safari/605.1.15")
MIN_INTERVAL = 4.0          # gentle rate limit between fetches (seconds)
_lock = threading.Lock(); _last = [0.0]

class ArticleError(Exception):
    def __init__(self, code, stage, msg, extra=None):
        super().__init__(f"{code}@{stage}: {msg}"); self.code = code; self.stage = stage; self.extra = extra or {}

def validate_url(url):
    u = urllib.parse.urlsplit((url or "").strip())
    if u.scheme != "https" or u.netloc != "mp.weixin.qq.com" or not (u.path.startswith("/s/") or u.path == "/s"):
        raise ArticleError("ARTICLE_URL_NOT_ALLOWED", "validate_url", "only https://mp.weixin.qq.com/s/... or /s?__biz=... article URLs are allowed")
    if u.path == "/s":
        q = urllib.parse.parse_qs(u.query)
        if not all(k in q for k in ("__biz", "mid", "idx", "sn")):
            raise ArticleError("ARTICLE_URL_NOT_ALLOWED", "validate_url", "long-form URL needs __biz/mid/idx/sn")
    return urllib.parse.urlunsplit(u)

def fetch(url, timeout=25):
    with _lock:
        wait = MIN_INTERVAL - (time.time() - _last[0])
        if wait > 0: time.sleep(wait)
        _last[0] = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.geturl(), r.read().decode("utf-8", "replace")
    except Exception as e:
        raise ArticleError("ARTICLE_FETCH_FAILED", "fetch", str(e)[:200])

class _Body(HTMLParser):
    BLOCK = {"p", "div", "section", "br", "h1", "h2", "h3", "h4", "li", "blockquote", "tr", "figure"}
    SKIP = {"script", "style"}
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth = 0; self.inside = False; self.skip = 0; self.parts = []; self.images = []
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if not self.inside:
            if tag == "div" and a.get("id") == "js_content":
                self.inside = True; self.depth = 1
            return
        if tag in ("br", "img", "hr", "input", "meta", "link", "source"):
            if tag == "br": self.parts.append("\n")
            if tag == "img":
                src = a.get("data-src") or a.get("src")
                if src and src.startswith("http"): self.images.append(src); self.parts.append("\n[图片]\n")
            return
        self.depth += 1
        if tag in self.SKIP: self.skip += 1
        if tag in self.BLOCK: self.parts.append("\n")
    def handle_endtag(self, tag):
        if not self.inside or tag in ("br", "img", "hr", "input", "meta", "link", "source"): return
        if tag in self.SKIP and self.skip: self.skip -= 1
        if tag in self.BLOCK: self.parts.append("\n")
        self.depth -= 1
        if self.depth == 0: self.inside = False
    def handle_data(self, d):
        if self.inside and not self.skip: self.parts.append(d)

def _var(page, name):
    m = re.search(r"var\s+%s\s*=\s*(?:htmlDecode\()?\s*(['\"])(.*?)\1" % re.escape(name), page)
    return html.unescape(m.group(2)).strip() if m else ""

def _meta_from_page(page):
    """Best-effort title/account/time even when the body cannot be parsed (captcha / empty)."""
    ct = _var(page, "ct") or ""
    pub = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(ct))) if ct.isdigit() else ""
    title = _var(page, "msg_title")
    if not title:
        m = re.search(r'<meta property="og:title" content="([^"]*)"', page)
        title = html.unescape(m.group(1)) if m else ""
    if not title:
        m = re.search(r"<title>([^<]*)</title>", page)
        if m:
            t = html.unescape(m.group(1)).strip()
            if t and "微信" not in t and "错误" not in t and "验证" not in t:
                title = t
    author = _var(page, "author")
    if not author:
        m = re.search(r'<meta name="author" content="([^"]*)"', page)
        author = html.unescape(m.group(1)).strip() if m else ""
    return {"title": title, "account": _var(page, "nickname"), "author": author, "account_id": _var(page, "user_name"),
            "publish_time": (pub + " CST") if pub else "", "publish_ts": int(ct) if ct.isdigit() else None,
            "digest": _var(page, "msg_desc"), "source_url": _var(page, "msg_source_url")}

def parse(page, url):
    meta = _meta_from_page(page)
    if re.search(r"环境异常|完成验证后即可继续访问|secitptpage/verify|wappoc_appmsgcaptcha", page):
        raise ArticleError("ARTICLE_VERIFICATION_REQUIRED", "parse",
                           "WeChat returned a verification (环境异常/captcha) page instead of the article",
                           {"partial": meta})
    if re.search(r"该内容已被发布者删除|此内容因违规无法查看|该内容已被删除|此内容被投诉且经审核涉嫌|内容无法查看|weui-msg__title[^>]*>\s*参数错误", page) and 'id="js_content"' not in page:
        raise ArticleError("ARTICLE_UNAVAILABLE", "parse",
                           "article deleted / removed / not viewable / invalid link (参数错误)", {"partial": meta})
    if 'id="js_content"' not in page:
        raise ArticleError("ARTICLE_PARSE_FAILED", "parse", "no #js_content in page (unknown page type)",
                           {"partial": meta})
    b = _Body(); b.feed(page)
    text = "".join(b.parts)
    text = re.sub(r"[ \t\u00a0\u3000]+", " ", text)
    text = "\n".join(l.strip() for l in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    plain = re.sub(r"\[图片\]|\s", "", text)
    if not plain:
        raise ArticleError("ARTICLE_EMPTY", "parse", "article body has no text (image-only or video article?)",
                           {"image_count": len(b.images), "image_urls": b.images, "partial": {**meta, "image_count": len(b.images), "image_urls": b.images}})
    text, _ = trim_article_end(text)
    return {"url": url, **meta, "text": text, "text_chars": len(text),
            "image_urls": b.images, "image_count": len(b.images), "method": "http_html_parse"}

PHONE_FALLBACK_CODES = {"ARTICLE_VERIFICATION_REQUIRED", "ARTICLE_EMPTY", "ARTICLE_PARSE_FAILED"}

def stitch_paragraphs(screens):
    """Merge OCR screen paragraphs with overlap dedupe. screens = list of list[str].
    Pure function — used by phone OCR and offline unit tests."""
    all_paras = []
    for paras in screens:
        paras = [p.strip() for p in (paras or []) if str(p).strip()]
        if all_paras and paras:
            drop = 0
            for k in range(min(len(paras), 8), 0, -1):
                if all_paras[-k:] == paras[:k]:
                    drop = k; break
            if drop == 0:
                recent = "\n".join(all_paras[-4:])
                while paras and (paras[0] in recent or any(paras[0] == x or (len(paras[0]) > 8 and paras[0] in x) for x in all_paras[-4:])):
                    paras = paras[1:]
            else:
                paras = paras[drop:]
        all_paras.extend(paras)
    text = "\n\n".join(all_paras)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text, all_paras

# End-of-article chrome / 留言区 markers (WeChat article pages + phone OCR).
# Prefer line-anchored patterns so body sentences that mention 留言/分享 are kept.
_ARTICLE_END_LINE_RES = [
    # (regex, snap_to_line_start, is_comment_row)
    (re.compile(r"^(写留言|精选留言|读者留言|发表评论)\b"), True, False),
    (re.compile(r"^留言\s*\d*\s*$"), True, False),
    (re.compile(r"^留言\s+\d+"), True, False),
    (re.compile(r"阅读原文"), False, False),
    (re.compile(r"\d+\s*篇原创内容"), False, False),
    (re.compile(r"^(相关阅读|推荐阅读|猜你喜欢|你可能还喜欢|大家都在看)"), True, False),
    (re.compile(r"^(版权声明|原创声明|侵权投诉)"), True, False),
    (re.compile(r"^已结束\s*$"), True, False),
    (re.compile(r"^(点赞|在看|分享|赞)\s*$"), True, False),
    # comment rows often OCR'd without the 留言 header: "昵称 省份 N小时前 回复 N"
    (re.compile(r"\d+\s*(小时|天|分钟)前\s*回复\s*\d+"), True, True),
    (re.compile(r"回复\s*\d+\s*$"), True, True),
]

_FOOTER_KEEP_RE = re.compile(r"责编|编辑|来源|编｜|编\||成功一定属于我们")

def find_article_end_index(text):
    """Char index of the first end-of-article chrome/comment, or None.
    Returns (cut_index, is_comment_row) or (None, False)."""
    if not text:
        return None, False
    best = None
    best_is_comment = False
    pos = 0
    lines = text.split("\n")
    for i, line in enumerate(lines):
        sline = line.strip()
        if sline:
            for rx, snap_line, is_comment in _ARTICLE_END_LINE_RES:
                m = rx.search(sline)
                if not m:
                    continue
                if snap_line:
                    # cut at start of this line's content within text
                    lead = len(line) - len(line.lstrip(" \t"))
                    cut = pos + lead
                else:
                    m2 = rx.search(line)
                    cut = pos + (m2.start() if m2 else 0)
                while cut > 0 and text[cut - 1] in " \t\r\n":
                    cut -= 1
                if best is None or cut < best:
                    best = cut
                    best_is_comment = is_comment
                break
        pos += len(line) + (1 if i < len(lines) - 1 else 0)
    return best, best_is_comment

def trim_article_end(text):
    """Drop trailing 留言/相关阅读/UI chrome and comment rows. Returns (text, trimmed_bool)."""
    text = text or ""
    cut, is_comment = find_article_end_index(text)
    if cut is None:
        return text, False
    out = text[:cut].rstrip()
    # When the hit was a comment row, also drop a short orphan comment-body
    # paragraph OCR'd above the "昵称 … 回复 N" header.
    if is_comment:
        while True:
            parts = re.split(r"\n\s*\n", out)
            if len(parts) < 2:
                break
            last = parts[-1].strip()
            if _FOOTER_KEEP_RE.search(last):
                break
            if len(last) > 120:
                break
            out = "\n\n".join(parts[:-1]).rstrip()
    return out, out != text

def paras_cut_at_end(paras):
    """During phone OCR: keep paragraphs before end chrome; truncate the hitting para.
    Returns (kept_paras, hit_end)."""
    kept = []
    for p in (paras or []):
        s = str(p) if p is not None else ""
        if not s.strip():
            continue
        cut, _ = find_article_end_index(s)
        if cut is not None:
            head = s[:cut].rstrip()
            if head.strip():
                kept.append(head)
            return kept, True
        kept.append(s)
    return kept, False


def get_article(url, max_chars=None):
    url = validate_url(url)
    st, final, page = fetch(url)
    if st != 200:
        raise ArticleError("ARTICLE_FETCH_FAILED", "fetch", f"HTTP {st}")
    r = parse(page, url)
    r["final_url"] = final
    if max_chars and r["text_chars"] > max_chars:
        r["original_chars"] = r["text_chars"]; r["text"] = r["text"][:max_chars]
        r["text_chars"] = len(r["text"]); r["truncated"] = True
    else:
        r["truncated"] = False
    return r

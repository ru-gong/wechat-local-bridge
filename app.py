#!/usr/bin/env python3
"""adb-wechat LAN service: HTTP API + single-worker serial queue for WeChat ops.
Stdlib only. Config: config.json (api_key, whitelist, host, port)."""
import shadow
import ts_route
import base64, cgi, datetime, json, os, queue, re, subprocess, sys, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import wechat_ops
import settings
import shlex
import send_ext  # noqa: F401 (adds send_text_ext to Ops)
import article_text
import unread_push
import maint
import chat_links
import message_media
import hashlib

CFG_PATH = os.path.join(BASE, "config.json")
CFG = json.load(open(CFG_PATH))
API_KEY = CFG["api_key"]; WHITELIST = CFG.get("whitelist", [])  # DEPRECATED: no longer a send gate (2026-10-19); sends are gated by exact title match in wechat_ops.title_matches

class _MaskStream:
    """2026-10-25.8: never write the api key to logs (request lines with ?api_key=, errors, ...)."""
    _RE = re.compile(r"((?:api_key|apikey|key|token)=)[^&\s\"'#]+", re.I)
    def __init__(self, inner, secret):
        self._i = inner; self._s = secret
    def write(self, t):
        if isinstance(t, str):
            if self._s: t = t.replace(self._s, "***")
            t = self._RE.sub(r"\1***", t)
        return self._i.write(t)
    def flush(self): return self._i.flush()
    def __getattr__(self, k): return getattr(self._i, k)
sys.stdout = _MaskStream(sys.stdout, API_KEY); sys.stderr = _MaskStream(sys.stderr, API_KEY)

HOST = CFG.get("host", "0.0.0.0"); PORT = int(CFG.get("port", 8765))
UPLOADS = os.path.join(BASE, "uploads"); os.makedirs(UPLOADS, exist_ok=True)
JOBS_FILE = os.path.join(BASE, "jobs.json")

def now():
    return datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")

JOBS = {}; JOB_ORDER = []; LOCK = threading.Lock(); Q = queue.Queue()
PHONE_LOCK = threading.Lock()
MEDIA_REQUEST_LOCK = threading.Lock()
MEDIA_PRINCIPAL = hashlib.sha256(API_KEY.encode()).hexdigest()
WS_HUB_BOX = {"hub": None}

# 2026-10-25.5: durable job store (SQLite). Retention: 90 days and at most 50000 jobs.
import sqlite3
JOBS_DB = os.path.join(BASE, "jobs.sqlite3")
RETENTION_DAYS = 90; RETENTION_MAX = 50000
_DB_LOCK = threading.Lock()

def _db():
    c = sqlite3.connect(JOBS_DB, timeout=30)
    c.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, seq INTEGER, created_ts REAL, data TEXT)")
    return c

def _persist(jobs):
    with _DB_LOCK:
        c = _db()
        try:
            with c:
                for j in jobs:
                    c.execute("INSERT INTO jobs(id, seq, created_ts, data) VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                              (j["id"], j.get("_seq", 0), j.get("_created_ts", time.time()), json.dumps(j, ensure_ascii=False, default=str)))
        finally:
            c.close()

def save_jobs(job=None):
    """Upsert the given job, or every unfinished job plus the most recent ones."""
    try:
        if job is not None:
            _persist([job]); return
        ids = set(JOB_ORDER[-50:]) | {i for i in JOB_ORDER if JOBS.get(i, {}).get("status") in ("queued", "running")}
        _persist([JOBS[i] for i in JOB_ORDER if i in ids and i in JOBS])
    except Exception as e:
        print(f"[{now()}] save_jobs failed: {e}", flush=True)

def load_jobs():
    """Load stored jobs at startup. Never re-executes anything: jobs that were queued or
    running when the service stopped are marked failed with INTERRUPTED."""
    cutoff = time.time() - RETENTION_DAYS * 86400
    with _DB_LOCK:
        c = _db()
        try:
            with c:
                c.execute("DELETE FROM jobs WHERE created_ts < ?", (cutoff,))
                c.execute("DELETE FROM jobs WHERE id NOT IN (SELECT id FROM jobs ORDER BY seq DESC LIMIT ?)", (RETENTION_MAX,))
            rows = c.execute("SELECT data FROM jobs ORDER BY seq ASC").fetchall()
        finally:
            c.close()
    changed = []
    for (d,) in rows:
        try:
            j = json.loads(d)
        except Exception:
            continue
        if j.get("status") in ("queued", "running"):
            was = j["status"]
            j["interrupted_while"] = was
            if j.get("type") in ("send_text", "send_file", "send_image"):
                j["send_tapped"] = (was == "running")   # unknown -> treat as possibly sent
            j["status"] = "failed"; j["error_code"] = "INTERRUPTED"
            j["error"] = f"service restarted while job was {was}; not re-executed"
            j["finished_at"] = now(); j["stage"] = "failed"
            j["progress"] = {"stage": "failed", "at": j["finished_at"]}
            changed.append(j)
        JOBS[j["id"]] = j; JOB_ORDER.append(j["id"])
    if changed:
        _persist(changed)
    print(f"[{now()}] loaded {len(rows)} stored jobs ({len(changed)} marked INTERRUPTED)", flush=True)

def _migrate_json():
    """one-time import of the old jobs.json snapshot"""
    try:
        if os.path.exists(JOBS_FILE) and not os.path.exists(JOBS_DB):
            old = json.load(open(JOBS_FILE))
            for k, j in enumerate(old):
                j.setdefault("_seq", k); j.setdefault("_created_ts", time.time())
            _persist(old)
    except Exception as e:
        print(f"[{now()}] jobs.json import failed: {e}", flush=True)

def new_job(jtype, params):
    jid = uuid.uuid4().hex[:12]
    job = {"id": jid, "type": jtype, "params": params, "status": "queued",
           "created_at": now(), "started_at": None, "finished_at": None,
           "result": None, "error": None, "error_code": None, "stage": None,
           "progress": None, "log": [],
           "_seq": int(time.time() * 1000), "_created_ts": time.time(), "_owner_scope": MEDIA_PRINCIPAL}
    with LOCK:
        JOBS[jid] = job; JOB_ORDER.append(jid); save_jobs()
    Q.put(jid)
    return job

def job_log(job, s):
    job["log"].append(str(s)); print(f"[job {job['id']}] {s}", flush=True)

def read_contract_violations(job):
    """round-7: voice_summary must agree with per-message flags/voice_status."""
    r = job.get("result")
    if job.get("status") != "succeeded" or not isinstance(r, dict):
        return []
    v = []; vs = r.get("voice_summary")
    msgs = [m for m in r.get("messages") or [] if m.get("type") == "voice"]
    if vs is None:
        return ["succeeded read without voice_summary"]
    att = [m for m in msgs if m.get("voice_status")]
    exp = {"found": len(msgs), "attempted": len(att),
           "transcribed": len([m for m in msgs if m.get("transcribed")]),
           "failed": len([m for m in att if not m.get("transcribed")])}
    for k, n in exp.items():
        if vs.get(k) != n: v.append(f"voice_summary.{k}={vs.get(k)} != {n}")
    vp = r.get("voice_processing")
    if vp is None:
        v.append("succeeded read without voice_processing")
    else:
        for k in ("found", "attempted", "transcribed", "failed", "not_returned"):
            if not isinstance(vp.get(k), int) or vp.get(k) < 0: v.append(f"voice_processing.{k} invalid")
        if isinstance(vp.get("attempted"), int):
            if vp["attempted"] != (vp.get("transcribed") or 0) + (vp.get("failed") or 0): v.append("voice_processing.attempted != transcribed+failed")
            if vp["attempted"] < (vs.get("attempted") or 0): v.append("voice_processing.attempted < voice_summary.attempted")
            if vp.get("not_returned") != vp["attempted"] - (vs.get("attempted") or 0): v.append("voice_processing.not_returned mismatch")
    for m in att:
        st = m["voice_status"]
        if bool(st.get("transcribed")) != bool(m.get("transcribed")): v.append("voice_status.transcribed != message.transcribed")
        if st.get("transcribed") and st.get("stage") != "done": v.append("transcribed voice with stage != done")
        if not st.get("transcribed") and not st.get("reason"): v.append("failed voice without reason")
    for m in msgs:
        if m.get("transcribed") and not m.get("voice_status"): v.append("transcribed voice without voice_status")
    v += read_extraction_violations(r)
    return v

def search_contract_violations(job):
    if job.get("type") == "fetch_message_media":
        return message_media.result_violations(job)
    """round-4 runtime contract: status/outcome/result/error_code must agree."""
    if job.get("type") == "read_messages":
        return read_contract_violations(job)
    if job.get("type") != "search_official_accounts":
        return []
    r = job.get("result"); st = job.get("status"); v = []
    if st == "succeeded":
        if not isinstance(r, dict): return ["succeeded without result"]
        if r.get("outcome") not in ("complete", "partial", "no_results"): v.append(f"succeeded with outcome={r.get('outcome')}")
        if job.get("error_code"): v.append("succeeded with error_code")
    elif st == "failed":
        if not job.get("error_code"): v.append("failed without error_code")
        if isinstance(r, dict) and r.get("outcome") != "failed": v.append(f"failed with outcome={r.get('outcome')}")
    if isinstance(r, dict):
        arts = r.get("articles") or []; fails = r.get("failures") or []; o = r.get("outcome")
        if r.get("count") != len(arts): v.append("count != len(articles)")
        if r.get("valid_links", len(arts)) != len(arts): v.append("valid_links != len(articles)")
        if r.get("failed_candidates", len(fails)) != len(fails): v.append("failed_candidates != len(failures)")
        if r.get("recoveries", 0) != len(r.get("recovery_events") or []): v.append("recoveries != len(recovery_events)")
        if o == "complete" and (not arts or fails): v.append("complete needs articles and no failures")
        if o == "partial" and (not arts or not fails): v.append("partial needs articles and failures")
        if o in ("no_results", "failed") and arts: v.append(f"{o} with articles")
        if o == "no_results" and fails: v.append("no_results with failures (use failed/NO_CANDIDATES_EXTRACTED)")
        for f in fails:
            if f.get("error_code") == "CANDIDATE_NOT_RELOCATED" and not f.get("relocation_trace"):
                v.append("CANDIDATE_NOT_RELOCATED without relocation_trace")
        idx = [a.get("candidate_index") for a in arts] + [f.get("candidate_index") for f in fails]
        if r.get("checked_candidates") is not None and any(i is not None and i > r["checked_candidates"] for i in idx):
            v.append("candidate_index > checked_candidates")
        v += search_diag_violations(job, r)
    return v

def search_diag_violations(job, r):
    """round-12: diagnostic arrays must stay within their declared bounds."""
    v = []
    ents = r.get("search_entries")
    if ents is not None:
        if len(ents) > 3: v.append("search_entries > 3 submissions")
        if [e.get("entry") for e in ents] != list(range(len(ents))): v.append("search_entries.entry not 0..n-1")
        for e in ents:
            ia = e.get("input_actions")
            if ia is not None and not (1 <= len(ia) <= 2): v.append(f"search_entries[{e.get('entry')}].input_actions not 1..2")
            if ia and any(x.get("confirmed") for x in ia[:-1]): v.append("input action after a confirmed one")
        if job.get("status") == "succeeded" and ents and not (ents[-1].get("keyword_confirmation") or {}).get("confirmed"):
            v.append("succeeded search whose last entry is not keyword-confirmed")
    if job.get("error_code") == "KEYWORD_NOT_CONFIRMED":
        if not ents or any((e.get("keyword_confirmation") or {}).get("confirmed") for e in ents):
            v.append("KEYWORD_NOT_CONFIRMED without all-unconfirmed search_entries")
    ta = r.get("tab_attempts")
    if ta is not None and len(ta) > 7: v.append("tab_attempts > 7")
    return v

def read_extraction_violations(r):
    """round-12: extraction_attempts are per screen. 2026-10-27.19: a screen may
    be extracted more than once (sparse-screen re-extract), so its attempts form
    one or more ladders normal->strict->big_budget. Inside a ladder the order
    must be legal and an ok attempt ends it; a new ladder (starting with
    normal) may only follow an ok attempt, an exhausted ladder (big_budget) or
    a ladder that ended on a salvaged failure. Anything else is a violation."""
    v = []; ea = r.get("extraction_attempts")
    if ea is None:
        return v
    by = {}
    for x in ea:
        if not isinstance(x.get("screen"), int): v.append("extraction_attempt without screen"); continue
        by.setdefault(x["screen"], []).append(x)
    order = {"normal": 0, "strict": 1, "big_budget": 2}
    for sc, xs in by.items():
        prev = None   # previous attempt in this screen
        for x in xs:
            name = x.get("attempt")
            if name not in order:
                v.append(f"screen {sc}: illegal attempt name"); prev = None; continue
            if prev is None:
                if name != "normal": v.append(f"screen {sc}: attempts not normal->strict->big_budget")
            elif prev.get("ok") or prev.get("attempt") == "big_budget" or (prev.get("salvaged") or 0) > 0:
                # previous ladder finished: only a fresh normal may follow
                if name != "normal":
                    v.append(f"screen {sc}: attempts after ok" if prev.get("ok") else f"screen {sc}: attempts not normal->strict->big_budget")
            else:
                if order[name] != order[prev["attempt"]] + 1: v.append(f"screen {sc}: attempts not normal->strict->big_budget")
            prev = x
    return v

# 2026-10-23.4: public article API exposes only neutral codes; internal codes stay in logs / jobs.json.
ARTICLE_ERROR_CODES = ["ARTICLE_URL_NOT_ALLOWED", "ARTICLE_FETCH_FAILED", "ARTICLE_UNAVAILABLE", "ARTICLE_EMPTY"]
_ARTICLE_CODE_MAP = {"ARTICLE_URL_NOT_ALLOWED": "ARTICLE_URL_NOT_ALLOWED", "ARTICLE_FETCH_FAILED": "ARTICLE_FETCH_FAILED",
                     "ARTICLE_UNAVAILABLE": "ARTICLE_UNAVAILABLE", "ARTICLE_EMPTY": "ARTICLE_EMPTY",
                     "ARTICLE_VERIFICATION_REQUIRED": "ARTICLE_FETCH_FAILED", "ARTICLE_PARSE_FAILED": "ARTICLE_FETCH_FAILED",
                     "ARTICLE_OCR_FAILED": "ARTICLE_FETCH_FAILED", "ARTICLE_OPEN_FAILED": "ARTICLE_FETCH_FAILED",
                     "NAVIGATION_FAILED": "ARTICLE_FETCH_FAILED", "CONTRACT_VIOLATION": "INTERNAL_ERROR", "INTERNAL_ERROR": "INTERNAL_ERROR"}
_ARTICLE_MSG = {"ARTICLE_URL_NOT_ALLOWED": "url must be a WeChat article link (https://mp.weixin.qq.com/s/...)",
                "ARTICLE_FETCH_FAILED": "article content could not be retrieved right now; try again later",
                "ARTICLE_UNAVAILABLE": "article is not available (deleted, restricted or invalid link)",
                "ARTICLE_EMPTY": "article has no text content",
                "INTERNAL_ERROR": "internal error"}
_ARTICLE_PUBLIC_KEYS = ("url", "outcome", "title", "account", "author", "publish_time", "digest", "source_url",
                        "text", "text_chars", "truncated", "original_chars", "image_urls", "image_count")
_ARTICLE_PUBLIC_PARAMS = ("url", "max_chars", "title", "account")

def public_article_code(code):
    return _ARTICLE_CODE_MAP.get(code or "", "ARTICLE_FETCH_FAILED") if code else None

def public_article_result(r, ok):
    """Whitelist the article fields; image fields only when the source provided real image URLs."""
    if not isinstance(r, dict):
        return None
    if not ok:
        return {"url": r.get("url", ""), "outcome": "failed"}
    out = {k: r[k] for k in _ARTICLE_PUBLIC_KEYS if k in r}
    out["outcome"] = "complete"
    if not out.get("author"): out.pop("author", None)
    if not r.get("image_urls"):
        out.pop("image_urls", None); out.pop("image_count", None)
    else:
        out["image_count"] = len(out["image_urls"])
    if not out.get("truncated"):
        out.pop("original_chars", None)
    return out

def public_article_brief(at):
    if not isinstance(at, dict):
        return at
    if at.get("status") == "ok":
        b = {"status": "ok", **{k: at[k] for k in ("title", "account", "author", "publish_time", "text", "text_chars", "truncated", "original_chars", "image_urls", "image_count") if k in at}}
        if not b.get("image_urls"):
            b.pop("image_urls", None); b.pop("image_count", None)
        if not b.get("author"): b.pop("author", None)
        return b
    c = public_article_code(at.get("error_code"))
    return {"status": "failed", "error_code": c, "error": _ARTICLE_MSG.get(c, _ARTICLE_MSG["ARTICLE_FETCH_FAILED"])}

_FORBIDDEN_PUBLIC_KEYS = {"method", "methods", "http_fallback_from", "phone_ocr", "log", "contract_violation", "final_url", "account_id", "publish_ts",
    "screenshot", "extraction_attempts", "tab_attempts", "search_entries", "input_actions", "relocation_trace", "page_state",
    "voice_processing", "voice_status", "keyword_confirmation", "copy_steps", "evidence", "timings_s", "recovery_events", "note",
    "phone_online", "adb_state", "focus", "debug_fault", "force_phone_ocr", "max_screens", "max_tokens", "source_from", "url_identity", "verified"}

def article_text_violations(job):
    """2026-10-23.1: runtime contract for fetch_article_text and search include_text."""
    v = []; r = job.get("result")
    if job.get("type") == "fetch_article_text" and isinstance(r, dict):
        if job.get("status") == "succeeded":
            if r.get("outcome") != "complete": v.append("succeeded fetch_article_text needs outcome=complete")
            if not isinstance(r.get("text"), str) or not r["text"].strip(): v.append("succeeded fetch_article_text needs non-empty text")
            elif r.get("text_chars") != len(r["text"]): v.append("text_chars != len(text)")
            if r.get("image_urls") and r.get("image_count") != len(r.get("image_urls") or []):
                v.append("image_count != len(image_urls)")
            if job.get("error_code"): v.append("succeeded job carries error_code")
        elif job.get("status") == "failed":
            if r.get("outcome") != "failed": v.append("failed fetch_article_text needs outcome=failed")
            if public_article_code(job.get("error_code")) not in ARTICLE_ERROR_CODES + ["INTERNAL_ERROR"]: v.append("failed fetch_article_text has unmappable error_code")
            if r.get("text"): v.append("failed fetch_article_text must not carry text")
    if job.get("type") == "fetch_article_text" and job.get("status") in ("succeeded", "failed"):
        pv = public_job(job); pr = pv.get("result") or {}
        leak = (_FORBIDDEN_PUBLIC_KEYS & (set(pv) | set(pr))) | ({"force_phone_ocr", "max_screens"} & set(pv.get("params") or {}))
        if leak: v.append(f"public view leaks {sorted(leak)}")
        if pv.get("stage") not in ("done", "failed"): v.append("public stage must be done|failed")
    if job.get("type") == "search_official_accounts" and isinstance(r, dict) and (job.get("params") or {}).get("include_text"):
        for a in r.get("articles") or []:
            at = a.get("article_text")
            if not isinstance(at, dict): v.append("include_text: article without article_text"); continue
            if at.get("status") == "ok":
                if not at.get("text") or at.get("text_chars") != len(at["text"]): v.append("include_text: ok article_text with bad text/text_chars")
            elif at.get("status") == "failed":
                if at.get("error_code") not in ARTICLE_ERROR_CODES or at.get("text"): v.append("include_text: failed article_text bad error_code/text")
            else: v.append("include_text: article_text.status must be ok|failed")
            if {"method", "stage"} & set(at): v.append("include_text: article_text leaks method/stage")
    return v


# ---------------- 2026-10-23.5: neutral public view for ALL job types ----------------
PUBLIC_ERROR_CODES = ["INVALID_REQUEST", "CHAT_NOT_FOUND", "CHAT_AMBIGUOUS", "CHAT_OPEN_FAILED", "MEMBER_NOT_FOUND", "QUOTE_NOT_FOUND", "NOT_SENT", "SENT_UNCONFIRMED", "INTERRUPTED", "SEND_FAILED", "READ_FAILED", "SEARCH_FAILED", "NO_RESULTS",
                      "ARTICLE_URL_NOT_ALLOWED", "ARTICLE_FETCH_FAILED", "ARTICLE_UNAVAILABLE", "ARTICLE_EMPTY", "INTERNAL_ERROR", "MAINTENANCE"]
PUBLIC_ERROR_CODES += ["READ_WRONG_PAGE", "READ_EXTRACTION_INCOMPLETE", "READ_WINDOW_GAP"]
PUBLIC_ERROR_CODES += list(message_media.ERRORS)

PUBLIC_MSG = {"INVALID_REQUEST": "invalid request parameters",
              "CHAT_NOT_FOUND": "no conversation whose name matches exactly; nothing was done",
              "CHAT_AMBIGUOUS": "more than one conversation whose name matches exactly; nothing was done",
              "CHAT_OPEN_FAILED": "a conversation was opened but its title could not be confirmed; nothing further was done",
              "MEMBER_NOT_FOUND": "a mentioned name does not match exactly one group member (or the chat is not a group); nothing was sent",
              "QUOTE_NOT_FOUND": "no single message matches the quote locator exactly; nothing was sent",
              "SEND_FAILED": "message could not be sent or delivery could not be confirmed",
              "INTERRUPTED": "the service restarted before this job finished; it was not re-executed. See interrupted_while and send_state",
              "NOT_SENT": "the message was definitely not sent; see failed_step; safe to fix and resubmit",
              "SENT_UNCONFIRMED": "the send action was performed but delivery could not be confirmed; the message may have been sent - read the chat before any retry, do not resend blindly",
              "READ_FAILED": "messages could not be read right now; try again later",
              "READ_WRONG_PAGE": "the current page is not the requested conversation; no messages returned",
              "READ_EXTRACTION_INCOMPLETE": "the requested message window is incomplete after automatic re-capture; no messages returned",
              "READ_WINDOW_GAP": "adjacent message windows could not be joined without a gap after automatic re-capture; no messages returned",
              "SEARCH_FAILED": "search could not be completed right now; try again later",
              "NO_RESULTS": "search returned no usable articles",
              "INTERNAL_ERROR": "internal error", **{k: v for k, v in _ARTICLE_MSG.items() if k != "INTERNAL_ERROR"}}
PUBLIC_MSG.update({k: v[1] for k,v in message_media.ERRORS.items()})
_PUBLIC_PARAMS = {"fetch_message_media": ("source_job_id", "message_index", "conversation"), "send_text": ("to", "text", "mentions", "quote"), "send_file": ("to", "upload_id", "local_path", "text", "mentions", "quote"),
                  "send_image": ("to", "upload_id", "local_path", "text", "mentions", "quote"),
                  "read_messages": ("conversation", "limit", "transcribe_voice", "with_links", "with_article_text"),
                  "search_official_accounts": ("keyword", "limit", "include_text", "text_max_chars"),
                  "fetch_article_text": _ARTICLE_PUBLIC_PARAMS}
_RUN_STAGE = {"fetch_message_media": "fetching", "send_text": "sending", "send_file": "sending", "send_image": "sending", "read_messages": "reading",
              "search_official_accounts": "searching", "fetch_article_text": "fetching"}
PUBLIC_STAGES = ["queued", "sending", "reading", "searching", "fetching", "done", "failed", "cancelled"]
LEAK_RE = re.compile(r"method|phone|adb|ocr|qwen|vision|screenshot|asr|sensevoice|model|token|fallback|手机|截图|识别|兜底|模型|视觉|语音截录", re.I)
_CONTENT_KEYS = {"sha256", "job_id", "source_job_id", "download", "image_texts", "card_title", "card_digest", "card_account", "article_key", "sent_time_text", "file_size", "id", "time_section", "quote", "author", "uncertain_parts", "text", "title", "account", "url", "source_url", "digest", "conversation", "sender", "keyword", "to",
                 "filename", "mentions", "duration_text", "label", "image_urls", "publish_time", "local_path", "upload_id", "time"}

def public_code(job):
    c = job.get("error_code") or ""; t = job.get("type"); e = str(job.get("error") or "")
    if t == "fetch_message_media":
        if job.get("status")=="cancelled" or c=="CANCELLED":return "MEDIA_CANCELLED"
        return "MEDIA_INTERRUPTED" if c == "INTERRUPTED" else (c if c in message_media.ERRORS else "MEDIA_BACKEND_FAILED")
    if t == "fetch_article_text":
        return public_article_code(c) or "ARTICLE_FETCH_FAILED"
    if c == "INTERRUPTED":
        return "INTERRUPTED"
    if c in ("CONTRACT_VIOLATION", "INTERNAL_ERROR"):
        return "INTERNAL_ERROR"
    if t in ("send_text", "send_file", "send_image") and c in ("MEMBER_NOT_FOUND", "QUOTE_NOT_FOUND"):
        return c
    if c in ("CHAT_NOT_FOUND", "CHAT_AMBIGUOUS", "CHAT_OPEN_FAILED", "MEMBER_NOT_FOUND", "QUOTE_NOT_FOUND",
             "NOT_SENT", "SENT_UNCONFIRMED", "READ_FAILED", "SEND_FAILED",
             "READ_WRONG_PAGE", "READ_EXTRACTION_INCOMPLETE", "READ_WINDOW_GAP"):
        return c
    if t in ("send_text", "send_file", "send_image", "read_messages"):
        if re.search(r"more than one conversation named|multiple conversations named", e):
            return "CHAT_AMBIGUOUS"
        if re.search(r"could not confirm title|title never confirmed|actual opened title|actual title", e):
            return "CHAT_OPEN_FAILED"
        if re.search(r"expected (conversation|recipient)|no exact-title|no conversation whose name", e):
            return "CHAT_NOT_FOUND"
        if re.search(r"file not found on host|upload_id not found", e):
            return "INVALID_REQUEST"
        if t == "read_messages":
            return "READ_FAILED"
        if "send_tapped" not in job:
            return "SEND_FAILED"   # jobs from before 2026-10-25.3
        return "SENT_UNCONFIRMED" if job.get("send_tapped") else "NOT_SENT"
    if t == "search_official_accounts":
        return "NO_RESULTS" if c == "NO_CANDIDATES_EXTRACTED" else "SEARCH_FAILED"
    return "INTERNAL_ERROR"

def _pub_message(m, index=None, ev=False):
    t = m.get("type")
    o = {"type": t, "sender": "" if t in ("time", "system") else m.get("sender", ""), "text": m.get("text", "")}
    if index is not None and ev: o["index"] = index
    if m.get("label"): o["label"] = m["label"]
    if "time_section" in m: o["time_section"] = m.get("time_section") or ""
    if "shared_history" in m: o["shared_history"] = bool(m["shared_history"])
    if m.get("unrecognized"): o["unrecognized"] = True
    if m.get("sender_unknown"): o["sender_unknown"] = True
    if m.get("quote"): o["quote"] = str(m["quote"])
    if t == "voice":
        o["transcribed"] = bool(m.get("transcribed"))
        if m.get("duration_text"): o["duration_text"] = m["duration_text"]
    if t == "image":
        o["described"] = bool(m.get("described"))
    for k in ("card_title", "card_digest", "card_account", "file_size"):
        if m.get(k): o[k] = m[k]
    if m.get("article_status"): o["article_status"] = m["article_status"]
    if "link_status" in m:   # only with_links reads
        o["url"] = m.get("url"); o["link_status"] = m["link_status"]
    if t == "text" and "numbers_checked" in m:
        o["numbers_checked"] = bool(m["numbers_checked"])
        if m.get("numbers_corrected"): o["numbers_corrected"] = True
    if t == "text" and "date_checked" in m:
        o["date_checked"] = bool(m["date_checked"])
    if m.get("date_conflict"): o["date_conflict"] = True
    if m.get("quote_conflict"): o["quote_conflict"] = True
    if m.get("conflict_resolved"): o["conflict_resolved"] = True; o["resolved_by"] = "verified"
    if m.get("conflict_variants"):
        o["conflict_variants"] = [{"text": str(v.get("text") or ""), "source": v.get("source"), "message_index": v.get("message_index")}
                                  for v in m["conflict_variants"] if isinstance(v, dict)]
    if m.get("uncertain"):
        o["uncertain"] = True; o["uncertain_parts"] = [str(x) for x in (m.get("uncertain_parts") or [])]
    if ev and t not in ("time", "system"):
        o["evidence_available"] = bool(m.get("_evidence"))
    return o

def _struct_anchors(r, msgs, job):
    """.11: anchors of the structured reader are optional provenance. They are re-validated
    against the exact public messages; an invalid map is omitted (never repaired), so a
    successful read is not turned into a contract failure by its optional anchors.
    Anchors of the dedicated reader are passed through unchanged (validated in finalize)."""
    a = r.get("date_anchors")
    if r.get("_read_mode") != "structured":
        return a
    try:
        import message_date_anchor
        jid = (job or {}).get("id")
        if not jid:
            return a
        return message_date_anchor.validate_map(a, msgs, jid)
    except (ValueError, KeyError, TypeError, OverflowError):
        return None

def _pub_read(r, ok, job=None):
    ev = "evidence_retention_days" in r
    msgs = [_pub_message(m, i, ev) for i, m in enumerate(r.get("messages") or [])] if ok else []
    v = [m for m in msgs if m["type"] == "voice"]
    return {"conversation": r.get("conversation", ""), "count": len([m for m in msgs if m["type"] not in ("time", "system")]),
            "is_group": bool(r.get("is_group")), "shared_count": r.get("shared_count"),
            "reached_start": bool(r.get("reached_top")),
            "messages": msgs,
            **({"date_anchors": _struct_anchors(r, msgs, job)} if ok and r.get("date_anchors") and _struct_anchors(r, msgs, job) else {}),
            **({"conflict_count": len([m for m in msgs if (m.get("quote_conflict") or m.get("date_conflict")) and not m.get("conflict_resolved")]),
                "conflict_resolved_count": len([m for m in msgs if m.get("conflict_resolved")]),
                "evidence_until": evidence_until(job)} if ev and ok else {}),
            "voice_summary": {"found": len(v), "transcribed": len([m for m in v if m["transcribed"]]),
                              "not_transcribed": len([m for m in v if not m["transcribed"]])},
            **({"links": [{k: x.get(k) for k in ("title", "account", "url", "link_status", "matched")} for x in (r.get("links") or [])] if ok else [],
                "links_complete": bool(r.get("links_complete")) if ok else False,
                "links_pending": int(r.get("links_pending") or 0) if ok else 0} if "links" in r else {}),
            **({"articles": [{k: a.get(k) for k in _ARTICLE_OUT if k in a} for a in (r.get("articles") or [])] if ok else [],
                "article_summary": dict(r.get("article_summary") or {}) if ok else {"requested": 0, "ok": 0, "partial": 0, "failed": 0}} if "articles" in r else {})}

_ARTICLE_OUT = ("message_index", "article_key", "conversation", "sent_time", "sent_time_text", "title", "account", "author", "publish_time",
                "url", "link_status", "article_status", "status_reason", "complete", "truncated", "text", "char_count", "paragraph_count",
                "image_count", "image_texts", "read_seconds")



def _read_job(job, ops, p):
    """read_messages job body (worker and internal maintenance verification share it)."""
    res = ops.read_messages(p["conversation"], p.get("limit", 20), p.get("transcribe_voice", True))
    if p.get("debug_fault") == "contract_violation" and isinstance(res, dict):
        # test-only: corrupt the returned-scope voice count to exercise the read runtime checker
        res["voice_summary"]["found"] = res["voice_summary"].get("found", 0) + 1
    if (p.get("with_links") is True or p.get("with_article_text") is True) and isinstance(res, dict) and res.get("_read_mode") == "structured":
        _structured_cards(job, ops, p, res)
    elif p.get("with_article_text") is True and isinstance(res, dict):
        import struct_read
        struct_read.attach_articles(res, None, p["conversation"])
    if p.get("with_links") is True and isinstance(res, dict) and "links" not in res:
        # 2026-10-26.17: restricted to one conversation (re-checked inside collect_links)
        try:
            cards, info = chat_links.collect_links(ops, p["conversation"], max_screens=min(30, int(res.get("screens") or 1) + 1))
        except Exception as e:
            job_log(job, f"links failed: {type(e).__name__}: {e}")
            cards, info = [], {"complete": False, "reason": str(e)[:200]}
        chat_links.attach(res, cards)
        res["links_complete"] = bool(info.get("complete"))
        job_log(job, f"links: {len(cards)} cards, info={info}")
    return res

def _structured_cards(job, ops, p, res):
    """2026-11-09.10: one pass over the card messages: links (with_links) and full text (with_article_text)."""
    import struct_read
    want_text = p.get("with_article_text") is True; want_links = p.get("with_links") is True
    info = None
    try:
        info = struct_read.collect_cards(ops, p["conversation"], res, want_text, want_link=True)
        job_log(job, f"cards: targets={info.get('targets')} done={len(info.get('results') or {})} complete={info.get('complete')} reason={info.get('reason')} seconds={info.get('seconds')}")
    except Exception as e:
        job_log(job, f"cards (structured) unavailable: {type(e).__name__}: {e}")
        info = None
    if want_links and info is not None:
        struct_read.attach_links(res, info)
    if want_text:
        struct_read.attach_articles(res, info, p["conversation"])

_CAND_STAGE = {"list_state": "open", "relocate_candidate": "open", "open_candidate": "open",
               "verify_candidate_match": "verify", "verify_article": "verify",
               "locate_copy_link": "link", "obtain_link": "link", "validate_url": "link", "dedupe": "link",
               "return_to_results": "open"}
_CAND_CODE = {"LIST_STATE_LOST": "CANDIDATE_OPEN_FAILED", "CANDIDATE_NOT_RELOCATED": "CANDIDATE_OPEN_FAILED",
              "CANDIDATE_OPEN_FAILED": "CANDIDATE_OPEN_FAILED", "NAVIGATION_FAILED": "CANDIDATE_OPEN_FAILED",
              "CANDIDATE_PAGE_MISMATCH": "CANDIDATE_MISMATCH", "ARTICLE_TYPE_UNDETERMINED": "CANDIDATE_NOT_ARTICLE",
              "NOT_OFFICIAL_ARTICLE": "CANDIDATE_NOT_ARTICLE", "COPY_LINK_NOT_FOUND": "CANDIDATE_LINK_FAILED",
              "COPY_NOT_CONFIRMED": "CANDIDATE_LINK_FAILED", "INVALID_ARTICLE_URL": "CANDIDATE_LINK_FAILED",
              "DUPLICATE_ARTICLE": "CANDIDATE_DUPLICATE"}
CANDIDATE_ERROR_CODES = sorted(set(_CAND_CODE.values()))

def _pub_failure(f):
    return {"candidate_index": f.get("candidate_index"), "title": f.get("target_title") or f.get("title") or "",
            "stage": _CAND_STAGE.get(f.get("stage"), "open"), "error_code": _CAND_CODE.get(f.get("error_code"), "CANDIDATE_OPEN_FAILED")}

def _pub_search(r, ok, include_text):
    arts = []
    for a in (r.get("articles") or []) if ok else []:
        o = {"candidate_index": a.get("candidate_index"), "title": a.get("title") or a.get("target_title") or "",
             "account": a.get("account") if a.get("account") is not None else (a.get("source") or ""), "url": a.get("url", "")}
        if a.get("author"): o["author"] = a["author"]
        if o["candidate_index"] is None: o.pop("candidate_index")
        if include_text and "article_text" in a:
            o["article_text"] = public_article_brief(a["article_text"])
        arts.append(o)
    out = {"keyword": r.get("keyword", ""), "limit": r.get("limit"), "outcome": r.get("outcome") if ok else "failed",
           "count": len(arts), "articles": arts, "failed_count": len(r.get("failures") or []),
           "failures": [_pub_failure(f) for f in (r.get("failures") or [])]}
    if ok is None:   # cancelled: keep what was collected
        pass
    if out["limit"] is None: out.pop("limit")
    if ok and include_text and isinstance(r.get("text_summary"), dict):
        out["text_summary"] = {k: r["text_summary"].get(k) for k in ("requested", "ok", "failed")}
    return out

def _pub_send(job, r):
    p = job.get("params") or {}
    o = {"to": p.get("to", ""), "sent": True, "confirmed": bool((r.get("verified") or {}).get("found", True))}
    if job.get("type") != "send_text" and r.get("filename"): o["filename"] = r["filename"]
    if p.get("mentions"): o["mentions"] = list(p["mentions"])
    if p.get("quote"): o["quoted"] = True
    if job.get("type") != "send_text" and p.get("text"):
        o["text_sent"] = bool(r.get("text_sent"))
    return o

def _secs(a, b):
    try:
        f = "%Y-%m-%d %H:%M:%S"
        return int((datetime.datetime.strptime(b[:19], f) - datetime.datetime.strptime(a[:19], f)).total_seconds())
    except Exception:
        return None

def public_job(job):
    """HTTP view of any job: input params + business fields only, neutral stage and error code.
    All diagnostics (log, attempts, internal codes/stages, file paths) stay server-side."""
    t = job.get("type"); st = job.get("status")
    if st == "running":
        stage = "fetching" if job.get("stage") == "article_fetch" else _RUN_STAGE.get(t, "running")
    else:
        stage = {"queued": "queued", "succeeded": "done", "failed": "failed", "cancelled": "cancelled"}.get(st, "running")
    code = public_code(job) if st == "failed" else None
    at = job.get("finished_at") if st in ("succeeded", "failed", "cancelled") else ((job.get("progress") or {}).get("at") or job.get("started_at") or job.get("created_at"))
    r = job.get("result"); ok = st == "succeeded"; res = None
    if st == "cancelled" and t == "search_official_accounts" and isinstance(r, dict):
        res = _pub_search(r, True, bool((job.get("params") or {}).get("include_text"))); res["outcome"] = "cancelled"
    if st in ("succeeded", "failed"):
        if t == "fetch_message_media":
            res = message_media.public_result(r) if ok else None
        elif t == "fetch_article_text":
            res = public_article_result(r, ok)
        elif t == "read_messages":
            res = _pub_read(r, ok, job) if isinstance(r, dict) else None
        elif t == "search_official_accounts":
            res = _pub_search(r, ok, bool((job.get("params") or {}).get("include_text"))) if isinstance(r, dict) else None
        elif t in ("send_text", "send_file", "send_image"):
            res = _pub_send(job, r) if ok and isinstance(r, dict) else None
            if not ok and job.get("text_sent_partial"):
                res = {"text_sent": True}
    prog = {"stage": stage, "at": at}
    jp = job.get("progress") or {}
    if st == "queued":
        with_q = [i for i in JOB_ORDER if JOBS.get(i, {}).get("status") == "queued"]
        prog["queue_position"] = (with_q.index(job["id"]) + 1) if job["id"] in with_q else None
        prog["jobs_ahead"] = (prog["queue_position"] or 1) - 1 + sum(1 for i in JOB_ORDER if JOBS.get(i, {}).get("status") == "running")
    if t == "search_official_accounts" and st != "queued":
        lim = (job.get("params") or {}).get("limit")
        if st == "running":
            prog.update(processed=int(jp.get("valid", 0) or 0) + int(jp.get("failed", 0) or 0), found=int(jp.get("valid", 0) or 0),
                        failed=int(jp.get("failed", 0) or 0), total=lim)
        elif isinstance(res, dict):
            prog.update(processed=res.get("count", 0) + res.get("failed_count", 0), found=res.get("count", 0),
                        failed=res.get("failed_count", 0), total=lim)
    if job.get("cancel_requested") and st == "running":
        prog["cancel_requested"] = True
    return {"id": job["id"], "type": t,
            "params": {k: v for k, v in (job.get("params") or {}).items() if k in _PUBLIC_PARAMS.get(t, ())},
            "status": st, "created_at": job.get("created_at"), "started_at": job.get("started_at"),
            "finished_at": job.get("finished_at"), "result": res,
            "queue_seconds": _secs(job.get("created_at"), job.get("started_at") or (job.get("finished_at") if st == "cancelled" else None)),
            "run_seconds": _secs(job.get("started_at"), job.get("finished_at")),
            "error": PUBLIC_MSG.get(code, "internal error") if code else None,
            "error_code": code, "stage": stage, "progress": prog,
            **({"interrupted_while": job.get("interrupted_while") or "running"} if code == "INTERRUPTED" else {}),
            **({"send_state": ("unconfirmed" if job.get("send_tapped") else "not_sent")} if code == "INTERRUPTED" and t in ("send_text", "send_file", "send_image") else {}),
            **({"failed_step": _pub_step(job, code)} if code in ("NOT_SENT", "SENT_UNCONFIRMED", "CHAT_NOT_FOUND", "CHAT_AMBIGUOUS", "CHAT_OPEN_FAILED", "MEMBER_NOT_FOUND", "QUOTE_NOT_FOUND") else {}),
            **({"retryable": True} if code in ("CHAT_OPEN_FAILED", "READ_FAILED", "SEARCH_FAILED", "ARTICLE_FETCH_FAILED", "SENT_UNCONFIRMED", "INTERRUPTED", "MAINTENANCE") else {}),
            **({"retryable": False} if code in ("CHAT_NOT_FOUND", "CHAT_AMBIGUOUS", "MEMBER_NOT_FOUND", "QUOTE_NOT_FOUND", "NOT_SENT", "INVALID_REQUEST", "NO_RESULTS", "ARTICLE_URL_NOT_ALLOWED", "ARTICLE_UNAVAILABLE", "ARTICLE_EMPTY") else {})}

def _pub_step(job, code):
    if code in ("CHAT_NOT_FOUND", "CHAT_AMBIGUOUS", "CHAT_OPEN_FAILED"): return "open_chat"
    if code == "MEMBER_NOT_FOUND": return "mention"
    if code == "QUOTE_NOT_FOUND": return "quote"
    st = job.get("send_step") or ""
    return st if st in ("open_chat", "quote", "mention", "compose", "send", "confirm") else "compose"

def public_leaks(obj, path="", typed_date_values=None):
    """Recursive scan of a public view: forbidden keys anywhere; leak words in keys and in non-content strings."""
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in _FORBIDDEN_PUBLIC_KEYS or LEAK_RE.search(k): out.append(f"key {path}/{k}")
            if k in _CONTENT_KEYS: continue
            out += public_leaks(v, f"{path}/{k}", typed_date_values)
    elif isinstance(obj, list):
        for i, v in enumerate(obj): out += public_leaks(v, f"{path}[{i}]", typed_date_values)
    elif isinstance(obj, str) and LEAK_RE.search(obj):
        if (typed_date_values or {}).get(path) != obj:
            out.append(f"value {path}")
    return out

def links_pending_violations(rr):
    """2026-10-30.20: links_pending must be a non-negative int and be 0 exactly
    when no message / card in the result is 待确认."""
    lp = rr.get("links_pending")
    if not isinstance(lp, int) or isinstance(lp, bool) or lp < 0:
        return ["links_pending must be a non-negative integer"]
    any_p = any(m.get("link_status") == "待确认" for m in rr.get("messages") or []) or \
            any(c.get("link_status") == "待确认" for c in rr.get("links") or [])
    if (lp == 0) == any_p:
        return ["links_pending inconsistent with link_status values"]
    return []

def conflict_violations(rr):
    """2026-11-01.21: a conflict always carries uncertain=true and >= 2 distinct variants; evidence indexes are positions."""
    v = []
    for i, m in enumerate(rr.get("messages") or []):
        if m.get("quote_conflict") or m.get("date_conflict"):
            vs = m.get("conflict_variants") or []
            if not m.get("uncertain") and not m.get("conflict_resolved"): v.append(f"message {i}: unresolved conflict without uncertain")
            if len({x.get("text") for x in vs}) < 2: v.append(f"message {i}: conflict needs >= 2 distinct variants")
            if any(x.get("source") not in ("message", "quote", "recheck") for x in vs): v.append(f"message {i}: bad variant source")
        if m.get("conflict_resolved") and not (m.get("quote_conflict") or m.get("date_conflict")): v.append(f"message {i}: conflict_resolved without a conflict")
        if m.get("conflict_resolved") and m.get("resolved_by") != "verified": v.append(f"message {i}: bad resolved_by")
        if "index" in m and m["index"] != i: v.append(f"message {i}: index mismatch")
    return v

EVIDENCE_RETENTION_DAYS = 30

def _finished_dt(job):
    try:
        return datetime.datetime.strptime(str(job.get("finished_at") or "")[:19], "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None

def evidence_until(job):
    f = _finished_dt(job or {})
    if not f: return None
    return (f + datetime.timedelta(days=EVIDENCE_RETENTION_DAYS)).strftime("%Y-%m-%d %H:%M:%S") + " CST"

def evidence_expired(job):
    f = _finished_dt(job or {})
    return f is not None and datetime.datetime.now() > f + datetime.timedelta(days=EVIDENCE_RETENTION_DAYS)

def prune_evidence():
    """Delete per-message evidence crops of jobs finished more than EVIDENCE_RETENTION_DAYS ago (only the evidence/ folder)."""
    import shutil
    n = 0
    with LOCK: lst = [JOBS[i] for i in JOB_ORDER if JOBS.get(i, {}).get("type") == "read_messages"]
    for j in lst:
        d = os.path.join(BASE, "jobs", j["id"], "evidence")
        if os.path.isdir(d) and evidence_expired(j):
            shutil.rmtree(d, ignore_errors=True); n += 1
    if n: print(f"[{now()}] evidence pruned for {n} jobs (older than {EVIDENCE_RETENTION_DAYS} days)", flush=True)
    return n

def _evidence_pruner():
    while True:
        try: prune_evidence()
        except Exception as e: print(f"[{now()}] evidence prune failed: {e}", flush=True)
        time.sleep(6 * 3600)

def evidence_lookup(jid, idx):
    """-> (http_code, body, png_bytes|None)"""
    j = JOBS.get(jid)
    if not j: return 404, {"error": "job not found", "error_code": "JOB_NOT_FOUND"}, None
    if j.get("type") != "read_messages" or j.get("status") != "succeeded":
        return 404, {"error": "evidence exists only for succeeded read_messages jobs", "error_code": "EVIDENCE_NOT_AVAILABLE"}, None
    r = j.get("result") or {}
    msgs = r.get("messages") or []
    if not (0 <= idx < len(msgs)): return 404, {"error": "no message with this index in the job result", "error_code": "MESSAGE_NOT_FOUND"}, None
    if "evidence_retention_days" not in r:
        return 404, {"error": "this job was read before evidence was offered", "error_code": "EVIDENCE_NOT_AVAILABLE"}, None
    if evidence_expired(j):
        return 410, {"error": f"evidence is kept {EVIDENCE_RETENTION_DAYS} days after the job finished", "error_code": "EVIDENCE_EXPIRED", "evidence_until": evidence_until(j)}, None
    e = msgs[idx].get("_evidence")
    f = os.path.join(BASE, "jobs", jid, e["file"]) if isinstance(e, dict) and e.get("file") else ""
    if not f or not os.path.exists(f):
        return 404, {"error": "no evidence for this message (time/system marker, or its bubble was not fully visible)", "error_code": "EVIDENCE_NOT_AVAILABLE"}, None
    png = open(f, "rb").read()
    body = {"job_id": jid, "index": idx, "type": msgs[idx].get("type"), "sender": msgs[idx].get("sender", ""),
            "text": msgs[idx].get("text", ""), "content_type": "image/png",
            "region": {"view": e.get("view"), "x": e.get("x"), "y": e.get("y"), "width": e.get("width"), "height": e.get("height"),
                       "view_width": e.get("view_width", 1080), "view_height": e.get("view_height", 2400),
                       "includes_quote": bool(e.get("includes_quote"))},
            "evidence_until": evidence_until(j)}
    return 200, body, png

def _typed_date_anchor_values(view):
    """Exact typed attestation leaves only; never exempt arbitrary hash-like text."""
    result = view.get("result")
    if view.get("type") != "read_messages" or view.get("status") != "succeeded" or not isinstance(result, dict):
        return {}
    anchors = result.get("date_anchors")
    if not anchors:
        return {}
    import message_date_anchor
    # Shape, public-message digest, quality, section/day and physical hashes
    # must all validate before any specific leaf bypasses keyword scanning.
    message_date_anchor.validate_map(anchors, result.get("messages") or [], view.get("id"))
    if not re.fullmatch(r"[a-f0-9]{12}", view.get("id") or ""):
        raise ValueError("date_anchor_job_id_contract")
    values = {}
    for index, anchor in anchors.items():
        root = "/result/date_anchors/" + index
        values[root + "/job_id"] = anchor["job_id"]
        values[root + "/message_sha256"] = anchor["message_sha256"]
        for key in ("small_sha256", "full_sha256"):
            values[root + "/capture_interval/" + key] = anchor["capture_interval"][key]
        for key in ("parent_id", "manifest_sha256", "body_response_sha256", "marker_response_sha256",
                    "body_identity_sha256", "marker_identity_sha256", "full_sha256", "small_sha256"):
            values[root + "/physical_source/" + key] = anchor["physical_source"][key]
    return values


def public_view_violations(job):
    if job.get("status") not in ("succeeded", "failed", "cancelled"):
        return []
    pv = public_job(job); v = []; typed_date_values = {}
    try:
        typed_date_values = _typed_date_anchor_values(pv)
    except (ValueError, KeyError, TypeError, OverflowError):
        v.append("date_anchor public contract invalid")
    v += [f"public view leak: {x}" for x in public_leaks(pv, typed_date_values=typed_date_values)]
    if pv["stage"] not in ("done", "failed", "cancelled"): v.append("public terminal stage must be done|failed|cancelled")
    if pv["type"] == "search_official_accounts" and isinstance(pv.get("result"), dict):
        rr = pv["result"]
        if rr.get("failed_count") != len(rr.get("failures") or []): v.append("failed_count != len(failures)")
        if rr.get("count") != len(rr.get("articles") or []): v.append("count != len(articles)")
        o = rr.get("outcome")
        if pv["status"] == "succeeded" and o == "partial" and not (rr["articles"] and rr["failures"]): v.append("partial needs articles and failures")
        if pv["status"] == "succeeded" and o == "complete" and rr.get("failures"): v.append("complete with failures")
        if any(f.get("error_code") not in CANDIDATE_ERROR_CODES or f.get("stage") not in ("open", "verify", "link") for f in rr.get("failures") or []):
            v.append("public failure entry has non-public stage/code")
    if pv["type"] == "read_messages" and isinstance(pv.get("result"), dict) and "links" in pv["result"]:
        v += links_pending_violations(pv["result"])
    if pv["type"] == "read_messages" and isinstance(pv.get("result"), dict):
        v += conflict_violations(pv["result"])
    if pv["status"] == "failed" and pv["error_code"] not in PUBLIC_ERROR_CODES: v.append("public error_code not in public set")
    return v

def finalize_job(job):
    """round-5: single terminal finalizer for success AND failure. Runs the
    runtime contract check, normalises a violating result, then derives
    job.stage / progress from the FINAL status+result and stamps
    progress.at == finished_at, all before the one save."""
    viol = search_contract_violations(job) + article_text_violations(job) + public_view_violations(job)
    if job.get("type") == "fetch_article_text" and (job.get("params") or {}).get("debug_fault") == "contract_violation" and not viol:
        viol = ["debug_fault=contract_violation (test-only injected violation)"]
    if viol:
        job_log(job, f"CONTRACT_VIOLATION: {viol}")
        orig = job.get("result")
        job["contract_violation"] = {"violations": viol, "original_status": job.get("status"),
                                     "original_error_code": job.get("error_code"), "original_result": orig}
        job["status"] = "failed"; job["error_code"] = "CONTRACT_VIOLATION"
        job["error"] = f"internal result contract violated: {viol}"
        job["stage"] = "contract_check"
        if isinstance(orig, dict) and job.get("type") == "read_messages":
            job["result"] = {"conversation": (job.get("params") or {}).get("conversation") or orig.get("conversation", ""), "count": 0, "messages": [],
                             "voice_summary": {"scope": "returned_messages", "found": 0, "attempted": 0, "transcribed": 0, "failed": 0},
                             "voice_processing": {"scope": "newest_screen_processed", "found": 0, "attempted": 0, "transcribed": 0, "failed": 0, "not_returned": 0},
                             "note": "normalised after CONTRACT_VIOLATION; the untouched original result is in job.contract_violation.original_result"}
        elif job.get("type") == "fetch_article_text":
            job["result"] = {"url": (job.get("params") or {}).get("url", ""), "outcome": "failed",
                             "note": "normalised after CONTRACT_VIOLATION; the untouched original result is in job.contract_violation.original_result"}
        elif isinstance(orig, dict):
            job["result"] = {k: orig.get(k) for k in ("keyword", "limit") if k in orig}
            job["result"].update({"outcome": "failed", "count": 0, "articles": [], "valid_links": 0,
                "checked_candidates": orig.get("checked_candidates", 0) if isinstance(orig.get("checked_candidates"), int) else 0,
                "failures": [], "failed_candidates": 0, "recoveries": 0, "recovered_candidates": 0,
                "recovery_events": [], "recovery_scope": "candidate stage only; initial navigation/tab retries are logged, not counted",
                "note": "normalised after CONTRACT_VIOLATION; the untouched original result is in job.contract_violation.original_result"})
            job["result"].setdefault("keyword", ""); job["result"].setdefault("limit", 1)
    else:
        job.pop("contract_violation", None)   # round-7: the diagnostic exists ONLY with CONTRACT_VIOLATION
    ts = now()
    job["finished_at"] = ts
    if job["status"] == "succeeded":
        job["stage"] = "completed"
    elif job["status"] == "cancelled":
        job["stage"] = "cancelled"
    elif not job.get("stage"):
        job["stage"] = "failed"
    prog = {k: v for k, v in (job.get("progress") or {}).items() if k not in ("stage", "at")}
    r = job.get("result")
    if job.get("type") == "search_official_accounts" and isinstance(r, dict):
        prog.update(checked=r.get("checked_candidates", 0), valid=r.get("valid_links", len(r.get("articles") or [])),
                    failed=r.get("failed_candidates", len(r.get("failures") or [])), outcome=r.get("outcome"))
        prog.pop("index", None); prog.pop("target_title", None)
    job["progress"] = {**prog, "stage": job["stage"], "at": ts}


def _run_fetch_article_text(job, ops, p, _prog):
    """HTTP first; on VERIFICATION/EMPTY/PARSE_FAILED automatically fall back to phone OCR.
    force_phone_ocr=true skips HTTP (test / explicit). include_text path does NOT use phone OCR."""
    url = p["url"]; max_chars = p.get("max_chars", 50000)
    force = bool(p.get("force_phone_ocr"))
    http_err = None; partial = {}
    if not force:
        _prog("article_fetch", {"url": url, "method": "http_html_parse"})
        try:
            res = article_text.get_article(url, max_chars)
            res["outcome"] = "complete"
            return res
        except article_text.ArticleError as e:
            http_err = e; partial = (e.extra or {}).get("partial") or {}
            if e.code not in article_text.PHONE_FALLBACK_CODES:
                raise wechat_ops.OpsError(e.code, e.stage, str(e),
                    report={"url": url, "outcome": "failed", **(e.extra or {})})
            job_log(job, f"HTTP path {e.code}; falling back to phone_vision_ocr (partial title={partial.get('title')!r})")
    else:
        job_log(job, "force_phone_ocr=true; skipping HTTP (still probing title via HTTP when possible)")
        if not p.get("title"):
            try:
                probe = article_text.get_article(url, max_chars)
                partial = {k: probe.get(k) for k in ("title", "account", "account_id", "publish_time", "publish_ts") if probe.get(k)}
            except article_text.ArticleError as e:
                partial = (e.extra or {}).get("partial") or {}; http_err = e
            except Exception:
                pass
    title = (p.get("title") or partial.get("title") or "").strip()
    account = (p.get("account") or partial.get("account") or "").strip()
    _prog("phone_open", {"url": url, "title": title, "http_error": getattr(http_err, "code", None)})
    try:
        res = ops.fetch_article_via_phone(url, title=title, account=account, max_chars=max_chars,
                                         max_screens=14)
    except wechat_ops.OpsError:
        raise
    except Exception as e:
        raise wechat_ops.OpsError("ARTICLE_OCR_FAILED", "phone_ocr", str(e)[:300],
            report={"url": url, "outcome": "failed", "title": title,
                    "http_error": getattr(http_err, "code", None)})
    if http_err is not None:
        res["http_fallback_from"] = http_err.code
    res["outcome"] = "complete"
    # phone OCR image_count is a placeholder count; image_urls stay []
    return res

def _fix_accounts(job, res):
    """.6: the list card may show the author byline; account = the official account name read from the
    article itself, author = byline (optional). The card name is kept only when the article cannot be read."""
    for i, a in enumerate(res.get("articles") or []):
        try:
            st_, fin, page = article_text.fetch(a.get("url", ""))
            meta = article_text._meta_from_page(page) if st_ == 200 else {}
        except Exception as e:
            meta = {}; job_log(job, f"account fix [{i}] failed: {e}")
        if meta.get("account"):
            a["account"] = meta["account"]; a["author"] = meta.get("author") or ""
            job_log(job, f"account fix [{i}]: card={a.get('source')!r} account={a['account']!r} author={a['author']!r}")
        else:
            a["account"] = a.get("source") or ""

def _attach_texts(job, res, max_chars):
    """search include_text: fetch body text for each article that got a URL. Text failures never change the
    search outcome/count; they are reported per article in article_text."""
    arts = res.get("articles") or []
    for i, a in enumerate(arts):
        job["stage"] = "article_fetch"; job["progress"] = {"stage": "article_fetch", "index": i + 1, "total": len(arts), "at": now()}; save_jobs()
        try:
            r = article_text.get_article(a.get("url", ""), max_chars)
            a["article_text"] = public_article_brief({"status": "ok", **r})
        except article_text.ArticleError as e:
            job_log(job, f"include_text[{i}] internal {e.code}@{e.stage}: {str(e)[:200]}")
            a["article_text"] = public_article_brief({"status": "failed", "error_code": e.code})
    res["text_summary"] = {"requested": True, "ok": sum(1 for a in arts if a["article_text"]["status"] == "ok"),
                           "failed": sum(1 for a in arts if a["article_text"]["status"] == "failed")}

LOG_ROTATE_BYTES = 20 * 1024 * 1024
LOG_ROTATE_KEEP = 5

def _log_rotator():
    """.15: copy-truncate rotation of logs/service.log (launchd keeps the fd open in append mode)."""
    import shutil
    path = os.path.join(BASE, "logs", "service.log")
    while True:
        try:
            if os.path.exists(path) and os.path.getsize(path) > LOG_ROTATE_BYTES:
                for i in range(LOG_ROTATE_KEEP - 1, 0, -1):
                    src = f"{path}.{i}"
                    if os.path.exists(src): os.replace(src, f"{path}.{i+1}")
                shutil.copyfile(path, path + ".1")
                with open(path, "r+") as f: f.truncate(0)
                print(f"[{now()}] INFO log rotated (> {LOG_ROTATE_BYTES} bytes, keep {LOG_ROTATE_KEEP})", flush=True)
        except Exception as e:
            print(f"log rotate failed: {e}", flush=True)
        time.sleep(60)

def worker():
    while True:
        jid = Q.get()
        while maint.is_on() and not maint.draining():   # safe_restart drains queued jobs
            time.sleep(2)
        job = JOBS.get(jid)
        if not job or job.get("status") != "queued":
            Q.task_done(); continue
        job["status"] = "running"; job["started_at"] = now(); save_jobs()
        workdir = os.path.join(BASE, "jobs", jid); os.makedirs(workdir, exist_ok=True)
        ops = wechat_ops.Ops(workdir, log_fn=lambda s: job_log(job, s))
        def _prog(stage, info):
            job["stage"] = stage; job["progress"] = {"stage": stage, **(info or {}), "at": now()}; save_jobs()
        ops.progress_cb = _prog
        ops.send_tapped = False; ops.send_step = ""
        ops.cancel_check = lambda: bool(job.get("cancel_requested"))
        PHONE_LOCK.acquire()
        try:
            t = job["type"]; p = job["params"]
            if t == "send_text":
                if p.get("mentions") or p.get("quote"):
                    res = ops.send_text_ext(p["to"], p["text"], p.get("mentions"), p.get("quote"))
                else:
                    res = ops.send_text(p["to"], p["text"])
            elif t in ("send_file", "send_image"):
                pre = None
                if p.get("text"):
                    pre = ops.send_text_ext(p["to"], p["text"], p.get("mentions"), p.get("quote"))
                    job["text_sent_partial"] = True
                    ops.send_tapped = False
                path = p.get("local_path") or ""
                if p.get("upload_id"):
                    path = os.path.join(UPLOADS, p["upload_id"])
                    if not os.path.exists(path):
                        raise RuntimeError(f"upload_id not found: {p['upload_id']}")
                if p.get("upload_id") and not os.path.exists(path):
                    raise RuntimeError(f"upload_id not found: {p['upload_id']}")
                res = ops.send_file_or_image(p["to"], path, is_image=(t == "send_image"))
                if pre is not None: res["text_sent"] = True
            elif t == "fetch_message_media":
                source = JOBS.get(p["source_job_id"])
                if source is None: raise message_media.MediaError("JOB_NOT_FOUND")
                if source.get("_owner_scope", MEDIA_PRINCIPAL) != MEDIA_PRINCIPAL: raise message_media.MediaError("MEDIA_FORBIDDEN")
                res = message_media.acquire(BASE, source, p["message_index"], p["conversation"], ops, p["_message_fingerprint"])
            elif t == "read_messages":
                res = _read_job(job, ops, p)
            elif t == "search_official_accounts":
                df = p.get("debug_fault")
                res = ops.search_official(p["keyword"], p.get("limit", 5), debug_fault=None if df == "contract_violation" else df)
                if df == "contract_violation" and isinstance(res, dict):
                    res["debug_fault"] = df; res["count"] = res.get("count", 0) + 1   # test-only: corrupt count to exercise the runtime checker
                if isinstance(res, dict):
                    _fix_accounts(job, res)
                if p.get("include_text") and isinstance(res, dict):
                    _attach_texts(job, res, p.get("text_max_chars", 20000))
            elif t == "fetch_article_text":
                res = _run_fetch_article_text(job, ops, p, _prog)
            else:
                raise RuntimeError(f"unknown job type {t}")
            job["result"] = res
            job["status"] = "cancelled" if isinstance(res, dict) and res.get("outcome") == "cancelled" else "succeeded"
        except wechat_ops.OpsError as e:
            job["error"] = f"{type(e).__name__}[{e.code}@{e.stage}]: {e}"
            job["error_code"] = e.code; job["stage"] = e.stage
            if e.report is not None:
                job["result"] = e.report
            job["status"] = "failed"; job_log(job, job["error"])
        except Exception as e:
            job["error"] = f"{type(e).__name__}: {e}"; job["status"] = "failed"
            if "could not reach chat list" in str(e):
                job["error_code"] = "NAVIGATION_FAILED"; job["stage"] = "navigation_recovery"
            elif job.get("type") in ("search_official_accounts", "fetch_article_text"):
                job["error_code"] = "INTERNAL_ERROR"
                if job.get("type") == "fetch_article_text":
                    job["result"] = {"url": job["params"].get("url", ""), "outcome": "failed"}
            job_log(job, job["error"])
        if job.get("status") == "failed" and job.get("type") in ("send_text", "send_file", "send_image"):
            job["send_tapped"] = bool(getattr(ops, "send_tapped", False))
            job["send_step"] = getattr(ops, "send_step", "") or ""
        try:
            finalize_job(job)
        except Exception as e:   # never leave a job half-finalised
            job_log(job, f"finalize_job crashed: {e}")
            job["finished_at"] = job.get("finished_at") or now()
            job["progress"] = {"stage": job.get("stage") or "failed", "at": job["finished_at"]}
        finally:
            # .15: whatever the outcome, park the phone on the chat list top before releasing it
            if getattr(ops, "step", 0) > 0:
                try:
                    ops.cancel_check = lambda: False
                    ops.rest_on_chat_list()
                except Exception as e:
                    job_log(job, f"rest_on_chat_list failed: {e}")
            try: PHONE_LOCK.release()
            except Exception: pass
        save_jobs(); Q.task_done()

def _adb_sel():
    s = settings.adb_serial()
    return ("-s " + shlex.quote(s) + " ") if s else ""

def health():
    def sh(cmd):
        try:
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15)
            return (r.stdout + r.stderr).strip()
        except Exception as e:
            return f"err {e}"
    state = sh(f'export PATH="$HOME/bin:$HOME/tools/platform-tools:$PATH"; adb {_adb_sel()}get-state 2>/dev/null')
    phone_online = (state == "device")
    focus = sh(f'export PATH="$HOME/bin:$HOME/tools/platform-tools:$PATH"; adb {_adb_sel()}shell dumpsys activity activities 2>/dev/null | grep -i topResumedActivity | head -1') if phone_online else ""
    scrcpy = sh("launchctl list 2>/dev/null | grep " + shlex.quote(settings.launchd_label("scrcpy")))
    m = re.search(r"^(\d+|-)\s", scrcpy or "")
    ready = phone_online and "com.tencent.mm" in (focus or "")
    print(f"[{now()}] health internal: state={state!r} focus={focus!r} scrcpy={scrcpy!r}", flush=True)
    return {"ok": True, "service": "wechat-service", "time": now(), "service_ready": bool(phone_online),
            "wechat_ready": bool(ready), "queue_pending": Q.qsize(), "jobs_total": len(JOBS),
            "maintenance": maint.get(), "service_version": SERVICE_VERSION,
            "unread_monitor": (WS_HUB_BOX["hub"].status() if WS_HUB_BOX.get("hub") is not None else None),
            "shadow_eval": shadow.health(),
            "judge_routing": {k: v for k, v in (ts_route._cfg().get("judge_routing") or {}).items()}}

SERVICE_VERSION = "2026-11-10.02"

def _validate_mq(body, t):
    """mentions / quote / caption text checks (2026-10-25.1)."""
    if "text" in body and t != "send_text" and (not isinstance(body["text"], str) or not body["text"].strip()):
        return "text must be a non-empty string"
    if t == "send_text" and not isinstance(body.get("text"), str):
        return "text must be a string"
    if "text" in body and isinstance(body["text"], str) and len(body["text"]) > 2000:
        return "text must be at most 2000 characters"
    if "mentions" in body:
        mv = body["mentions"]
        if not isinstance(mv, list) or not 1 <= len(mv) <= 10 or any(not isinstance(x, str) or not x.strip() or len(x) > 64 for x in mv):
            return "mentions must be a list of 1..10 non-empty names (each <= 64 chars)"
        if any(not wechat_ops.strip_emoji(x) for x in mv):
            return "each mention must contain characters other than emoji"
        if len(set(wechat_ops.strip_emoji(x) for x in mv)) != len(mv):
            return "mentions must not repeat a name (emoji are ignored when comparing names)"
    if "quote" in body:
        q = body["quote"]
        if not isinstance(q, dict) or set(q) - {"sender", "text", "time_section"}:
            return "quote must be an object with sender, text and optional time_section"
        if not isinstance(q.get("sender"), str) or not q["sender"].strip() or not isinstance(q.get("text"), str) or not q["text"].strip():
            return "quote.sender and quote.text must be non-empty strings"
        if "time_section" in q and not isinstance(q["time_section"], str):
            return "quote.time_section must be a string"
    if t != "send_text" and (body.get("mentions") or body.get("quote")) and not body.get("text"):
        return "mentions/quote with send_file/send_image need 'text' (sent first, then the file)"
    return None
OPENAPI = json.load(open(os.path.join(BASE, 'openapi.json'), encoding='utf-8'))

def media_request(jid, index, conversation, create=False):
    source = JOBS.get(jid)
    if source is not None and source.get("_owner_scope", MEDIA_PRINCIPAL) != MEDIA_PRINCIPAL:
        raise message_media.MediaError("MEDIA_FORBIDDEN")
    ref, msg, fp = message_media.validate(source, jid, index, conversation)
    with MEDIA_REQUEST_LOCK:
        with LOCK: snapshot=list(JOBS.values())
        old = [j for j in snapshot if j.get("type") == "fetch_message_media" and (not j.get("_validation_mode") or j.get("_validation_accepted")) and (j.get("params") or {}).get("source_job_id") == jid and (j.get("params") or {}).get("message_index") == index]
        if old:
            old.sort(key=lambda j: j.get("_seq", 0)); j=old[0]
            if j["params"].get("_message_fingerprint") != fp:
                raise message_media.MediaError("MEDIA_REFERENCE_CHANGED")
            return j
        if not create: raise message_media.MediaError("MEDIA_NOT_REQUESTED")
        if maint.is_on(): return None
        return new_job("fetch_message_media", {"source_job_id":jid,"message_index":index,"conversation":conversation,"_message_fingerprint":fp})

class H(BaseHTTPRequestHandler):
    def _base_url(self):
        """Base URL as the caller reached this service (Host header); no deployment address is hard-coded."""
        host = (self.headers.get("Host") or "").strip()
        if not host or not re.fullmatch(r"[A-Za-z0-9.\-\[\]:]+", host):
            host = "<%s>:%d" % ("LAN_IP", PORT)
        return "http://" + host

    def log_message(self, *a):  # keep logs concise
        print(f"[{now()}] {self.address_string()} {a[0] % a[1:] if a[1:] else a[0]}", flush=True)
    def _json(self, code, obj):
        if code == 400 and isinstance(obj, dict) and "error_code" not in obj:
            obj = {**obj, "error_code": "INVALID_REQUEST"}
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def _auth(self):
        return self.headers.get("X-API-Key", "") == API_KEY
    def _need_auth(self):
        if not self._auth():
            self._json(401, {"error": "unauthorized: missing or wrong X-API-Key header"}); return False
        return True
    def _maint_reject(self):
        b = maint.error_body()
        data = json.dumps(b, ensure_ascii=False).encode()
        self.send_response(503); self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Retry-After", str(b["retry_after"]))
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def _admin_maint(self, method):
        if method == "GET":
            return self._json(200, maint.get())
        try:
            n = int(self.headers.get("Content-Length", "0")); body = json.loads(self.rfile.read(n) or b"{}")
        except Exception as e:
            return self._json(400, {"error": f"bad JSON: {e}"})
        on = body.get("on"); ra = body.get("retry_after"); rs = body.get("reason")
        if not isinstance(on, bool):
            return self._json(400, {"error": "'on' must be boolean"})
        if ra is not None and (type(ra) is not int or not 0 <= ra <= 86400):
            return self._json(400, {"error": "retry_after must be an integer 0..86400"})
        if rs is not None and (not isinstance(rs, str) or len(rs) > 300):
            return self._json(400, {"error": "reason must be a string (<= 300 chars)"})
        st = maint.set_state(on, rs, ra)
        print(f"[{now()}] maintenance {'ON' if on else 'OFF'} via admin endpoint", flush=True)
        if not on and WS_HUB_BOX["hub"] is not None:
            WS_HUB_BOX["hub"].request_scan()
        return self._json(200, st)
    def _media_endpoint(self, match, create=False):
        if not self._auth():
            return self._json(401, {"error_code":"UNAUTHORIZED","error":"a valid X-API-Key is required"})
        try:
            try: index=int(match.group(2))
            except ValueError: raise message_media.MediaError("MEDIA_WRONG_INDEX")
            if create:
                n=int(self.headers.get("Content-Length", "0"))
                if n<0 or n>4096: return self._json(400,{"error_code":"INVALID_REQUEST","error":"invalid request body"})
                try: body=json.loads(self.rfile.read(n) or b"{}")
                except Exception: return self._json(400,{"error_code":"INVALID_REQUEST","error":"invalid JSON"})
                if not isinstance(body,dict) or set(body)!={"conversation"}: return self._json(400,{"error_code":"INVALID_REQUEST","error":"only conversation is accepted"})
                conversation=body.get("conversation")
            else:
                q=parse_qs(urlparse(self.path).query)
                if set(q)!={"conversation"} or len(q["conversation"])!=1:return self._json(400,{"error_code":"INVALID_REQUEST","error":"one complete conversation is required"})
                conversation=q["conversation"][0]
            if not isinstance(conversation,str) or not conversation.strip() or len(conversation)>300:
                return self._json(400,{"error_code":"INVALID_REQUEST","error":"one complete conversation is required"})
            j=media_request(match.group(1),index,conversation,create)
            if j is None: return self._maint_reject()
            state=j.get("status"); result=j.get("result")
            if state=="failed":
                code=public_code(j);return self._json(message_media.ERRORS.get(code,(409,"attachment acquisition failed"))[0], {"media_job_id":j["id"],"status":"failed","error_code":code,"error":PUBLIC_MSG.get(code,"attachment acquisition failed")})
            if state=="cancelled":raise message_media.MediaError("MEDIA_CANCELLED")
            if state!="succeeded":return self._json(202,{"media_job_id":j["id"],"status":state,"poll":f"/jobs/{j['id']}"})
            binary=message_media.content(result,os.path.join(BASE,"jobs",j["id"]))
            if match.group(3)=="/content":
                from urllib.parse import quote
                self.send_response(200);self.send_header("Content-Type",result["mime_type"])
                self.send_header("Content-Length",str(len(binary)))
                self.send_header("Content-Disposition","attachment; filename*=UTF-8''"+quote(result["filename"],safe=""))
                self.send_header("X-Content-SHA256",result["sha256"]);self.send_header("Cache-Control","private, no-store")
                self.end_headers();self.wfile.write(binary);return
            return self._json(200,{"media_job_id":j["id"],"status":"succeeded",**message_media.public_result(result)})
        except message_media.MediaError as e:
            return self._json(e.http,{"error_code":e.code,"error":message_media.ERRORS[e.code][1]})
        except (TypeError,ValueError):
            return self._json(400,{"error_code":"INVALID_REQUEST","error":"invalid request"})

    def do_GET(self):
        u = urlparse(self.path)
        mm=re.fullmatch(r"/jobs/([\w-]+)/messages/([^/]+)/media(/content)?",u.path)
        if mm: return self._media_endpoint(mm)
        if u.path in ("/ws", "/subscribe") and maint.is_on():
            return self._maint_reject()
        if u.path in ("/ws", "/subscribe"):
            if WS_HUB_BOX["hub"] is None:
                return self._json(503, {"error": "websocket not ready"})
            return unread_push.try_ws_upgrade(self, WS_HUB_BOX["hub"], API_KEY)
        if u.path == "/health":
            return self._json(200, health())
        if u.path == "/guide":
            gp = os.path.join(BASE, "AI_GUIDE.md")
            try:
                body = open(gp, encoding="utf-8").read()
            except Exception as e:
                return self._json(500, {"error": f"guide unavailable: {e}"})
            self.send_response(200); self.send_header("Content-Type", "text/markdown; charset=utf-8")
            data = body.encode(); self.send_header("Content-Length", str(len(data))); self.end_headers()
            self.wfile.write(data); return
        if not self._need_auth(): return
        if u.path == "/admin/maintenance":
            return self._admin_maint("GET")
        if u.path == "/admin/judge_stats":   # internal, not documented
            q = parse_qs(u.query)
            if q.get("recent"):
                return self._json(200, {"recent": ts_route.recent(int(q["recent"][0]), bool(q.get("fallback")))})
            return self._json(200, {"stats": ts_route.stats(float(q.get("hours", ["24"])[0]))})
        if u.path == "/admin/shadow_stats":   # internal, not documented
            q = parse_qs(u.query)
            if q.get("recent"):
                return self._json(200, {"recent": shadow.recent(int(q["recent"][0]), bool(q.get("disagree")))})
            return self._json(200, shadow.stats(q.get("hours", [None])[0]))
        if maint.is_on() and not (u.path == "/jobs" or re.match(r"^/jobs/[\w-]+$", u.path) or re.match(r"^/jobs/[\w-]+/messages/\d+/evidence$", u.path)):
            return self._maint_reject()
        if u.path in ("/capabilities",):
            return self._json(200, {"service": "wechat-service", "service_version": SERVICE_VERSION,
                "base_url": self._base_url(), "auth_header": "X-API-Key",
                "job_types": ["send_text", "send_file", "send_image", "read_messages", "search_official_accounts", "fetch_article_text", "fetch_message_media"],
                "async": True, "serial_queue": True, "read_limit_max": 200, "search_limit_max": 10,
                "job_storage": "job records persist across service restarts; retention 90 days and at most 50000 jobs; jobs queued or running at a restart are never re-executed and become INTERRUPTED (interrupted_while; send jobs: send_state not_sent / unconfirmed - read the chat before retrying)",
                "websocket": {"endpoint": "ws://" + self._base_url()[len("http://"):] + "/ws", "auth": "X-API-Key header, ?api_key= query, or first message {op:auth,api_key}", "subscribe": "send {op:subscribe,conversations:[name,...],snapshot?:bool,replace?:bool}; pushes {type:unread,conversation,unread_count,has_dot,at,visible} (unread_count null + has_dot true = red dot without number) when a subscribed chat's unread badge appears or changes; background list check about every 10 minutes (snapshot:true checks immediately); never opens chats; skips polls while a job is running; ping->{type:pong}", "keepalive": "server closes the TCP connection (no close frame) after 120s without any client message; send {op:ping} every 30-60s; subscriptions are per connection and lost on disconnect - reconnect with backoff, re-auth, re-subscribe with snapshot:true; pushes only while connected (no replay)", "name_match": "same exact / emoji-stripped rule as send/read"},
                "send_failure_codes": "NOT_SENT = definitely not sent (failed_step gives the step), safe to fix and resubmit; SENT_UNCONFIRMED = send performed but not confirmed, read the chat before any retry and never resend blindly; a failed send_file/send_image whose result is {text_sent: true} already delivered its text",
                "name_emoji_rule": "emoji (skin tones, ZWJ sequences, flags, keycaps, variation selectors included) and whitespace that only borders them are ignored when comparing conversation names, group titles and mention names; all other characters must match exactly; more than one match after ignoring emoji, or an emoji-only name, means nothing is done",
                "recipient_rule": "send/read only act on a conversation whose name matches exactly (a trailing group member count like (12) and emoji are ignored); zero match -> CHAT_NOT_FOUND, multiple matches -> CHAT_AMBIGUOUS, opened but title not confirmed -> CHAT_OPEN_FAILED (retryable); nothing is sent or read on these failures. Opening a chat may take 7-15s extra for a title re-check; a wrong-chat retry may add up to 1-2 minutes",
                "stages": PUBLIC_STAGES, "error_codes": PUBLIC_ERROR_CODES,
                "typical_duration": {"send_text": "about 1-2 minutes; with quote or mentions about 3-6 minutes", "send_file": "about 2-4 minutes", "send_image": "about 2-4 minutes",
                                     "read_messages": "about 1-6 minutes for a private chat; a whole group (~100 messages) about 23-33 minutes", "search_official_accounts": "about 2-4 minutes per article",
                                     "fetch_article_text": "a few seconds; some articles up to ~15 minutes"},
                "statuses": ["queued", "running", "succeeded", "failed", "cancelled"],
                "cancel": "POST /jobs/{id}/cancel: queued -> removed (200); running search -> stops before next article, keeps found articles (202); otherwise 409",
                "limits_strict": "out-of-range limit/text_max_chars/max_chars -> HTTP 400 INVALID_REQUEST, no job created",
                "search_failure_codes": CANDIDATE_ERROR_CODES,
                "message_number_check": "text messages with digits carry numbers_checked / numbers_corrected / uncertain / uncertain_parts",
                "message_date_check": "text messages with date words (下周/下下周/周三/明天/后天/5号/10月30日 ...) carry date_checked; a second independent check that disagrees -> date_conflict=true + conflict_variants, then automatic verification: verified -> text = verified version, date_checked=true, conflict_resolved=true, resolved_by=verified; not verifiable -> uncertain=true and the text is left as first read",
                "message_date_anchors": "group reads (2026-11-09.11) may add result.date_anchors {message_index: anchor}: only for text messages whose time divider and body were fully visible in one capture, sender known and no uncertainty; anchor.date (YYYY-MM-DD Beijing) dates the time section (section_clock_is_exact_message_time=false, supplier_commitment_inferred=false); v1 = 今天/昨天/前天 HH:MM or HH:MM dividers, v2 = M月D日 / YYYY年M月D日 HH:MM dividers with year_rule label_year|capture_year; no anchor = no reliable evidence (never inferred)",
                "message_sender_unknown": "a group message whose sender cannot be determined is kept: sender empty, sender_unknown=true, uncertain=true, uncertain_parts contains 发送人未识别; the read does not fail and the sender is never guessed; system notices are type=system with their original text",
                "message_quote_conflict": "when a quote box and the quoted message in the same result differ, both messages carry quote_conflict=true and conflict_variants [{text, source: message|quote|recheck, message_index}]; each is verified automatically: verified -> verified text/quote adopted, conflict_resolved=true, resolved_by=verified, conflict uncertainty removed; not verifiable -> uncertain=true and no version is chosen; result.conflict_count = unresolved conflicts, result.conflict_resolved_count = verified ones",
                "original_message_media": {"request":"POST /jobs/{job_id}/messages/{index}/media", "submission":"use this dedicated endpoint, not POST /jobs", "body":{"conversation":"complete source conversation"}, "poll":"GET same path with ?conversation=...", "download":"GET same path + /content with ?conversation=...", "queue":"same serial task queue", "retention_days":30, "read_only":True},
                "message_evidence": {"endpoint": "GET /jobs/{job_id}/messages/{index}/evidence[?format=png]", "index": "position in result.messages (also returned as messages[].index)",
                    "returns": "image of only that message's own bubble (with its quote box when present) + region {view, x, y, width, height, view_width, view_height, includes_quote}; never a whole view",
                    "availability": "messages[].evidence_available; succeeded read_messages jobs from 2026-11-01.21 on", "retention": "30 days after the job finished (result.evidence_until); then HTTP 410 EVIDENCE_EXPIRED",
                    "errors": ["JOB_NOT_FOUND", "MESSAGE_NOT_FOUND", "EVIDENCE_NOT_AVAILABLE", "EVIDENCE_EXPIRED"]},
                "timing_fields": "queue_seconds, run_seconds (measured, not a guarantee)",
                "read_messages_group": {
                    "supported": True,
                    "name_rule": "conversation must equal the group name exactly; a trailing member count like (11) is ignored; same rule for sending",
                    "limit": "1-200",
                    "fields": ["is_group", "sender", "sender_unknown", "quote", "time_section", "shared_history", "shared_count", "reached_start", "unrecognized"],
                    "shared_history": "messages shared to you when you were added (before the 'shared N messages' divider) -> true; later messages -> false; shared_count = N",
                    "image_text": "image messages return readable text inside the image in text",
                    "measured_duration": "whole group of ~100 messages with limit=200: about 23-33 minutes (measured, not a guarantee)",
                    "cancel": "cancellable while queued; not once running",
                    "known_limitations": ["an emoji at the end of a member nickname may be returned as a similar emoji"],
                    "multi_screen_join": "if adjacent screens cannot be joined without a gap after automatic re-capture -> READ_WINDOW_GAP (or READ_EXTRACTION_INCOMPLETE when the window is incomplete); no partial messages are returned; time-separator presence/absence and time-text length differences alone do not fail the join",
                    "read_only": True},
                "read_messages_links": {"param": "with_links (boolean, default false)", "scope": "only conversations listed in the service configuration (links_allowed_conversations); true for any other conversation -> HTTP 400 INVALID_REQUEST, no job created",
                    "message_fields": "url (confirmed https://mp.weixin.qq.com link or null), link_status (ok | 待确认; never guessed)",
                    "result_fields": ["links", "links_complete", "links_pending"],
                    "result_semantics": "links_complete=true only means every card in the read range was checked (not that every link was obtained); links_pending = number of link items still 待确认 (0 means every link in this result is confirmed); per item use link_status", "duration": "about 20-60 s extra per card"},
                "read_messages_article_text": {"param": "with_article_text (boolean, default false)", "scope": "same conversation rule as with_links; other conversations -> HTTP 400 INVALID_REQUEST, no job created",
                    "message_fields": "card messages also carry card_title, card_digest, card_account and (with with_article_text) article_status",
                    "result_fields": ["articles", "article_summary"],
                    "article_fields": list(_ARTICLE_OUT),
                    "article_status": "ok = whole body read without a gap; partial = body read but something is missing (see status_reason, complete=false); failed = body not read (text empty). Never treat partial/failed as complete",
                    "text_format": "Markdown plain text: paragraphs separated by a blank line, ## / ### headings, '- ' list items, Markdown tables, pictures as [图] or [图: caption] in place, videos as [视频]; ads, like/comment/share areas are not included",
                    "image_texts": "reserved, always [] for now",
                    "duration": "about 1.5-3 minutes extra per article (long articles more); keep a job to a few articles or allow a long timeout",
                    "read_only": True},
                "send_mentions_quote": {
                    "mentions": "send_text (and the text part of send_file/send_image) accepts mentions: [name, ...] (1-10); each name must equal exactly one group member's displayed name; real @ mentions are inserted in that order before the text; otherwise MEMBER_NOT_FOUND and nothing is sent; group chats only",
                    "quote": "quote: {sender, text, time_section?} as returned by read_messages (sender 'me' for own messages); exactly one message in the recent part of the chat must match; otherwise QUOTE_NOT_FOUND and nothing is sent; private and group chats",
                    "quote_with_file_or_image": "a file or image cannot itself carry a quote: send_file/send_image with quote/mentions require text; the quoted (and @-mentioning) text message is sent first, then the file/image right after as a separate message",
                    "quote_search_scope": "the most recent part of the chat (roughly the newest 20-40 messages)",
                    "result_fields": ["mentions", "quoted", "text_sent"],
                    "known_limitations": ["members with identical displayed names cannot be mentioned (MEMBER_NOT_FOUND)", "a quote locator must match the message text exactly, including punctuation"]},
                "maintenance": "while on: new requests -> HTTP 503 {error_code: MAINTENANCE, retry_after} (+Retry-After header); /health, /guide, /jobs, /jobs/{id} stay available; new WS connections and subscribe refused, unread pushes paused; running job finishes, queued jobs wait (before a planned restart, already queued jobs finish first); state in /health; toggle POST /admin/maintenance {on, reason?, retry_after?}",
                "docs": "GET /guide (markdown), GET /openapi.json"})
        if u.path == "/openapi.json":
            return self._json(200, OPENAPI)
        if u.path == "/jobs":
            with LOCK: lst = [JOBS[i] for i in JOB_ORDER[-30:]][::-1]
            return self._json(200, {"jobs": [{k: public_job(j)[k] for k in ("id","type","status","created_at","finished_at","error_code")} for j in lst]})
        me = re.match(r"^/jobs/([\w-]+)/messages/(\d+)/evidence$", u.path)
        if me:
            code, body, png = evidence_lookup(me.group(1), int(me.group(2)))
            fmt = (parse_qs(u.query).get("format") or ["json"])[0]
            if png is not None and fmt == "png":
                self.send_response(200); self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png))); self.end_headers(); self.wfile.write(png); return
            if png is not None:
                body["image_base64"] = base64.b64encode(png).decode()
            return self._json(code, body)
        m = re.match(r"^/jobs/([\w-]+)$", u.path)
        if m:
            j = JOBS.get(m.group(1))
            if j and j.get("type")=="fetch_message_media":
                try:
                    p=j.get("params") or {};source=JOBS.get(p.get("source_job_id"))
                    if source is not None and source.get("_owner_scope",MEDIA_PRINCIPAL)!=MEDIA_PRINCIPAL:raise message_media.MediaError("MEDIA_FORBIDDEN")
                    _,_,fp=message_media.validate(source,p.get("source_job_id"),p.get("message_index"),p.get("conversation"))
                    if p.get("_message_fingerprint")!=fp:raise message_media.MediaError("MEDIA_REFERENCE_CHANGED")
                except message_media.MediaError as e:
                    return self._json(e.http,{"error_code":e.code,"error":message_media.ERRORS[e.code][1]})
            return self._json(200 if j else 404, public_job(j) if j else {"error": "job not found"})
        return self._json(404, {"error": "not found"})
    def do_POST(self):
        u = urlparse(self.path)
        mm=re.fullmatch(r"/jobs/([\w-]+)/messages/([^/]+)/media(/content)?",u.path)
        if mm and not mm.group(3): return self._media_endpoint(mm,True)
        if not self._need_auth(): return
        if u.path == "/admin/maintenance":
            return self._admin_maint("POST")
        if maint.is_on():
            return self._maint_reject()
        if u.path == "/uploads":
            ctype = self.headers.get("Content-Type", "")
            if "multipart/form-data" not in ctype:
                return self._json(400, {"error": "expected multipart/form-data with field 'file'"})
            env = {"REQUEST_METHOD": "POST", "CONTENT_TYPE": ctype, "CONTENT_LENGTH": self.headers.get("Content-Length", "0")}
            try:
                form = cgi.FieldStorage(fp=self.rfile, headers=self.headers, environ=env)
                item = form["file"]
                fname = os.path.basename(item.filename or "upload.bin")
                uid = f"{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:8]}_{fname}"
                dest = os.path.join(UPLOADS, uid)
                with open(dest, "wb") as f:
                    while True:
                        chunk = item.file.read(1024 * 256)
                        if not chunk: break
                        f.write(chunk)
                return self._json(200, {"upload_id": uid, "filename": fname, "size": os.path.getsize(dest),
                                         "note": "use upload_id in send_file/send_image job"})
            except Exception as e:
                return self._json(400, {"error": f"upload failed: {e}"})
        mc = re.match(r"^/jobs/([\w-]+)/cancel$", u.path)
        if mc:
            with LOCK:
                j = JOBS.get(mc.group(1))
                if not j:
                    return self._json(404, {"error": "job not found"})
                st = j.get("status")
                if st == "queued":
                    j["status"] = "cancelled"; j["stage"] = "cancelled"; j["finished_at"] = now()
                    j["progress"] = {"stage": "cancelled", "at": j["finished_at"]}; job_log(j, "cancelled while queued"); save_jobs()
                    return self._json(200, {"job_id": j["id"], "status": "cancelled", "note": "removed from queue; nothing was executed"})
                if st == "running" and j.get("type") == "search_official_accounts":
                    j["cancel_requested"] = True; job_log(j, "cancel requested while running"); save_jobs()
                    return self._json(202, {"job_id": j["id"], "status": "running", "cancel_requested": True,
                                            "note": "search stops before the next article; articles already found are kept"})
                return self._json(409, {"error": f"job is {st}; only queued jobs, or running searches, can be cancelled", "error_code": "INVALID_REQUEST"})
        if u.path == "/jobs":
            try:
                n = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception as e:
                return self._json(400, {"error": f"bad JSON: {e}"})
            t = body.get("type", "")
            # No whitelist gate (removed 2026-10-19). Sends are gated at send time
            # by exact conversation-title match inside wechat_ops (see AI_GUIDE.md).
            if t in ("send_text", "send_file", "send_image"):
                to = body.get("to", "")
                if not isinstance(to, str) or not wechat_ops.strip_emoji(to):
                    return self._json(400, {"error": "'to' must be a name containing characters other than emoji"})
                if t == "send_text" and not body.get("text"):
                    return self._json(400, {"error": "send_text needs 'text'"})
                if t in ("send_file", "send_image") and not (body.get("local_path") or body.get("upload_id")):
                    return self._json(400, {"error": "send_file/send_image needs 'local_path' or 'upload_id' (from POST /uploads)"})
                if t in ("send_file", "send_image") and body.get("upload_id") and not os.path.exists(os.path.join(UPLOADS, os.path.basename(str(body["upload_id"])))):
                    return self._json(400, {"error": "upload_id not found"})
                err = _validate_mq(body, t)
                if err:
                    return self._json(400, {"error": err})
            elif t == "read_messages":
                if not body.get("conversation"):
                    return self._json(400, {"error": "read_messages needs 'conversation'"})
                if not isinstance(body["conversation"], str) or not wechat_ops.strip_emoji(body["conversation"]):
                    return self._json(400, {"error": "'conversation' must be a name containing characters other than emoji"})
                lv = body.get("limit", 20)
                if type(lv) is not int or not 1 <= lv <= 200:
                    return self._json(400, {"error": "limit must be an integer 1..200"})
                if not isinstance(body.get("transcribe_voice", True), bool):
                    return self._json(400, {"error": "transcribe_voice must be boolean"})
                if body.get("debug_fault") not in (None, "contract_violation"):
                    return self._json(400, {"error": "read_messages debug_fault must be contract_violation (test-only)"})
                if "with_links" in body:
                    if not isinstance(body["with_links"], bool):
                        return self._json(400, {"error": "with_links must be boolean", "error_code": "INVALID_REQUEST"})
                    if body["with_links"] and not chat_links.chat_allowed(body["conversation"]):
                        return self._json(400, {"error": "with_links is not available for this conversation", "error_code": "INVALID_REQUEST"})
                if "with_article_text" in body:
                    if not isinstance(body["with_article_text"], bool):
                        return self._json(400, {"error": "with_article_text must be boolean", "error_code": "INVALID_REQUEST"})
                    if body["with_article_text"] and not chat_links.chat_allowed(body["conversation"]):
                        return self._json(400, {"error": "with_article_text is not available for this conversation", "error_code": "INVALID_REQUEST"})
            elif t == "search_official_accounts":
                if not body.get("keyword"):
                    return self._json(400, {"error": "search needs 'keyword'"})
                lv = body.get("limit", 5)
                if type(lv) is not int or not 1 <= lv <= 10:
                    return self._json(400, {"error": "limit must be an integer 1..10"})
                if body.get("debug_fault") not in (None, "mismatch", "mismatch_unrecoverable", "verify_unparsable", "copy_skip", "contract_violation"):
                    return self._json(400, {"error": "debug_fault must be one of mismatch|mismatch_unrecoverable|verify_unparsable|copy_skip|contract_violation (test-only)"})
                if not isinstance(body.get("include_text", False), bool):
                    return self._json(400, {"error": "include_text must be boolean"})
                tv = body.get("text_max_chars", 20000)
                if type(tv) is not int or not 1000 <= tv <= 200000:
                    return self._json(400, {"error": "text_max_chars must be an integer 1000..200000"})
            elif t == "fetch_article_text":
                try:
                    body["url"] = article_text.validate_url(body.get("url") if isinstance(body.get("url"), str) else "")
                except article_text.ArticleError as e:
                    return self._json(400, {"error": _ARTICLE_MSG["ARTICLE_URL_NOT_ALLOWED"], "error_code": "ARTICLE_URL_NOT_ALLOWED"})
                mv = body.get("max_chars", 50000)
                if type(mv) is not int or not 1000 <= mv <= 200000:
                    return self._json(400, {"error": "max_chars must be an integer 1000..200000"})
                if body.get("debug_fault") not in (None, "contract_violation"):
                    return self._json(400, {"error": "fetch_article_text debug_fault must be contract_violation (test-only)"})
                body.pop("force_phone_ocr", None); body.pop("max_screens", None)   # not public; ignored
                for hk in ("title", "account"):
                    if body.get(hk) is not None and not isinstance(body.get(hk), str):
                        return self._json(400, {"error": f"{hk} must be string"})
            else:
                return self._json(400, {"error": f"unknown type {t!r}"})
            job = new_job(t, body)
            return self._json(202, {"job_id": job["id"], "status": "queued", "poll": f"/jobs/{job['id']}"})
        return self._json(404, {"error": "not found"})

def _jobs_busy():
    with LOCK:
        return any(JOBS.get(i, {}).get("status") in ("queued", "running") for i in JOB_ORDER) or Q.qsize() > 0

if __name__ == "__main__":
    _migrate_json(); load_jobs()
    hub = unread_push.UnreadHub(PHONE_LOCK, _jobs_busy, BASE, lambda s: print(f"[{now()}] {s}", flush=True), API_KEY)
    hub.start(); WS_HUB_BOX["hub"] = hub
    def _ensure_reading_aid():
        try:
            import struct_read
            struct_read.ensure_service(lambda s: print(f"[{now()}] {s}", flush=True))
        except Exception as e:
            print(f"[{now()}] reading aid check failed: {type(e).__name__}: {e}", flush=True)
    threading.Thread(target=_ensure_reading_aid, daemon=True).start()
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=_log_rotator, daemon=True).start()
    threading.Thread(target=_evidence_pruner, daemon=True).start()
    print(f"[{now()}] adb-wechat service listening on {HOST}:{PORT} recipient_rule=exact-title-match queue=serial ws=/ws", flush=True)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()

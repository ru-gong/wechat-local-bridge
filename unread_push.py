"""WebSocket unread-summary push: subscribe to conversation names, poll chat-list badges."""
import json, os, threading, time, traceback
from urllib.parse import parse_qs

import ws_proto
import wechat_ops
import maint

WATCH_INTERVAL = 600
WATCH_WORKDIR_NAME = "_ws_watcher"

class WsClient:
    def __init__(self, handler, peer):
        self.handler = handler
        self.peer = peer
        self.send_lock = threading.Lock()
        self.subs = set()          # requested display names
        self.last = {}             # req_name -> (unread, at) last pushed
        self.alive = True
        self.authed = False

    def send(self, obj):
        if not self.alive:
            return False
        try:
            data = ws_proto.encode_json(obj)
            with self.send_lock:
                self.handler.wfile.write(data)
                self.handler.wfile.flush()
            return True
        except Exception:
            self.alive = False
            return False

    def send_raw(self, frame: bytes):
        if not self.alive:
            return False
        try:
            with self.send_lock:
                self.handler.wfile.write(frame)
                self.handler.wfile.flush()
            return True
        except Exception:
            self.alive = False
            return False


class UnreadHub:
    def __init__(self, phone_lock, jobs_busy_fn, base_dir, log_fn, api_key):
        self.phone_lock = phone_lock
        self.jobs_busy_fn = jobs_busy_fn
        self.base_dir = base_dir
        self.log = log_fn
        self.api_key = api_key
        self.clients = []
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self._thread = None
        self.round_seq = 0
        self.last_scan = None      # {round_id, at, screens, elapsed_s, stop_reason, complete, ...}
        self.last_error = None

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="unread-watcher", daemon=True)
        self._thread.start()

    def add(self, client: WsClient):
        with self.lock:
            self.clients.append(client)

    def remove(self, client: WsClient):
        with self.lock:
            if client in self.clients:
                self.clients.remove(client)
        client.alive = False

    def all_subs(self):
        with self.lock:
            names = set()
            for c in self.clients:
                if c.alive and c.authed:
                    names |= set(c.subs)
            return names

    def _loop(self):
        while True:
            self.wake.wait(timeout=WATCH_INTERVAL)
            self.wake.clear()
            try:
                self._poll_once()
            except Exception as e:
                self.log(f"unread watcher error: {e}\n{traceback.format_exc()}")

    def request_scan(self):
        self.wake.set()

    def _poll_once(self):
        subs = self.all_subs()
        if not subs:
            return
        if maint.is_on():
            self.log("unread watcher: paused (maintenance)")
            return
        if self.jobs_busy_fn():
            self.log("unread watcher: skip poll (job queue busy)")
            return
        if not self.phone_lock.acquire(blocking=False):
            self.log("unread watcher: skip poll (phone busy)")
            return
        items = []
        try:
            if self.jobs_busy_fn():
                self.log("unread watcher: skip poll (job started)")
                return
            workdir = os.path.join(self.base_dir, "jobs", WATCH_WORKDIR_NAME)
            os.makedirs(workdir, exist_ok=True)
            ops = wechat_ops.Ops(workdir, log_fn=lambda s: self.log(f"ws-scan {s}"))
            items = self._scan(ops)
            self.log(f"unread watcher: scanned {len(items)} rows for {len(subs)} subscriptions")
        except Exception as e:
            self.log(f"unread watcher scan failed: {e}")
            items = None
        finally:
            self.phone_lock.release()
        if items is None:
            return
        self._dispatch(items, snapshot=False)

    def _match_map(self, items, req_names):
        """Map each requested name to at most one item (exact emoji-stripped match). Ambiguous -> None."""
        out = {}
        for req in req_names:
            hits = [it for it in items if wechat_ops.title_matches(it.get("title", ""), req)]
            if len(hits) == 1:
                out[req] = hits[0]
            elif len(hits) == 0:
                out[req] = None
            else:
                out[req] = "ambiguous"
        return out

    def _scan(self, ops):
        """One monitor round with the configured hard cap; record status; ERROR record on cap."""
        try:
            cfg = json.load(open(os.path.join(self.base_dir, "config.json"), encoding="utf-8"))
        except Exception:
            cfg = {}
        max_screens = int(cfg.get("unread_scan_max_screens", 20))
        max_seconds = int(cfg.get("unread_scan_max_seconds", 180))
        self.round_seq += 1
        rid = time.strftime("%Y%m%d-%H%M%S") + f"-{self.round_seq}"
        items = ops.list_unread_badges(want=sorted(self.all_subs()), max_screens=max_screens, max_seconds=max_seconds)
        info = dict(getattr(ops, "scan_info", {}) or {})
        st = {"round_id": rid, "at": time.strftime("%Y-%m-%d %H:%M:%S %Z"), **info,
              "conversations_seen": len(items), "max_screens": max_screens, "max_seconds": max_seconds}
        self.last_scan = st
        if not info.get("complete", True):
            err = {"code": "UNREAD_SCAN_LIMIT", "round_id": rid, "at": st["at"], "screens": info.get("screens"),
                   "elapsed_s": info.get("elapsed_s"), "conversations_seen": len(items),
                   "stop_reason": info.get("stop_reason"), "missing": info.get("missing")}
            self.last_error = err
            self.log("ERROR UNREAD_SCAN_LIMIT " + json.dumps(err, ensure_ascii=False))
        return items

    def status(self):
        def pub(d, keys):
            return None if d is None else {k: d.get(k) for k in keys if k in d}
        return {"last_scan": pub(self.last_scan, ("round_id", "at", "screens", "elapsed_s", "complete", "conversations_seen", "stop_reason")),
                "last_error": pub(self.last_error, ("code", "round_id", "at", "screens", "elapsed_s", "conversations_seen"))}

    def _log_push(self, c, m, ok):
        self.log("INFO ws push to %s: %s%s" % (c.peer, json.dumps({k: m.get(k) for k in ("conversation", "unread_count", "has_dot", "at", "visible")}, ensure_ascii=False), "" if ok else " (send failed)"))

    def _dispatch(self, items, snapshot=False):
        with self.lock:
            clients = [c for c in self.clients if c.alive and c.authed and c.subs]
        for c in clients:
            matched = self._match_map(items, list(c.subs))
            for req, hit in matched.items():
                if hit == "ambiguous":
                    c.send({"type": "error", "error": "ambiguous conversation name", "conversation": req,
                            "error_code": "CHAT_AMBIGUOUS"})
                    continue
                if hit is None:
                    # not visible on list screens we scanned — do not invent zeros
                    if snapshot:
                        m = {"type": "unread", "conversation": req, "unread_count": 0, "has_dot": False, "at": False,
                             "visible": False}
                        self._log_push(c, m, c.send(m))
                    continue
                unread = int(hit.get("unread") or 0)
                at = bool(hit.get("at")); dot = bool(hit.get("dot")) and unread == 0
                prev = c.last.get(req)
                cur = (unread, at, dot)
                if snapshot or prev is None or prev != cur:
                    # First observation of (0, False, no dot) without snapshot: skip (no change of interest)
                    if not snapshot and prev is None and unread == 0 and not at and not dot:
                        c.last[req] = cur
                        continue
                    m = _unread_msg(req, unread, at, dot)
                    ok = c.send(m)
                    self._log_push(c, m, ok)
                    if ok:
                        c.last[req] = cur

    def handle_client(self, handler, authed_already: bool):
        peer = handler.address_string()
        client = WsClient(handler, peer)
        client.authed = authed_already
        self.add(client)
        self.log(f"INFO ws client connected {peer} (authed={bool(authed_already)})")
        try:
            if client.authed:
                client.send({"type": "hello", "service": "wechat-service", "endpoint": "/ws",
                             "ops": ["auth", "subscribe", "unsubscribe", "ping", "snapshot"]})
            else:
                client.send({"type": "hello", "service": "wechat-service", "endpoint": "/ws",
                             "auth_required": True, "hint": "send {\"op\":\"auth\",\"api_key\":\"...\"} first"})
            handler.connection.settimeout(120)
            while client.alive:
                frame = ws_proto.read_frame(handler.rfile)
                if frame is None:
                    break
                opcode, data = frame
                if opcode == 0x8:  # close
                    client.send_raw(ws_proto.encode_close())
                    break
                if opcode == 0x9:  # ping
                    client.send_raw(ws_proto.encode_pong(data)); continue
                if opcode == 0xA:  # pong
                    continue
                if opcode != 0x1:
                    continue
                try:
                    msg = json.loads(data.decode("utf-8"))
                except Exception:
                    client.send({"type": "error", "error": "invalid JSON"}); continue
                if not isinstance(msg, dict):
                    client.send({"type": "error", "error": "message must be a JSON object"}); continue
                op = msg.get("op") or msg.get("type")
                if op == "auth":
                    if msg.get("api_key") == self.api_key:
                        client.authed = True
                        self.log(f"INFO ws auth ok {peer} (key=***)")
                        client.send({"type": "authed", "ok": True})
                    else:
                        self.log(f"INFO ws auth rejected {peer} (key=***)")
                        client.send({"type": "error", "error": "unauthorized", "error_code": "UNAUTHORIZED"})
                        break
                    continue
                if not client.authed:
                    client.send({"type": "error", "error": "unauthorized: auth first", "error_code": "UNAUTHORIZED"})
                    continue
                if op == "ping":
                    client.send({"type": "pong", "t": msg.get("t")}); continue
                if op in ("subscribe", "snapshot") and maint.is_on():
                    client.send({"type": "error", **maint.error_body()}); continue
                if op in ("subscribe", "unsubscribe", "snapshot"):
                    convs = msg.get("conversations")
                    self.log("INFO ws %s from %s: %s%s" % (op, peer, json.dumps(convs, ensure_ascii=False),
                             " replace" if msg.get("replace") else ""))
                    if not isinstance(convs, list) or not all(isinstance(x, str) and x.strip() for x in convs):
                        client.send({"type": "error", "error": "conversations must be a non-empty list of strings",
                                     "error_code": "INVALID_REQUEST"}); continue
                    if any(not wechat_ops.strip_emoji(x) for x in convs):
                        client.send({"type": "error", "error": "conversation names must contain non-emoji characters",
                                     "error_code": "INVALID_REQUEST"}); continue
                    if op == "subscribe":
                        if msg.get("replace"):
                            client.subs = set(convs)
                            client.last = {k: v for k, v in client.last.items() if k in client.subs}
                        else:
                            client.subs |= set(convs)
                        client.send({"type": "subscribed", "conversations": sorted(client.subs)})
                        if msg.get("snapshot"):
                            self._scan_for_client(client, snapshot=True)
                        else:
                            self.request_scan()
                    elif op == "unsubscribe":
                        for x in convs:
                            client.subs.discard(x); client.last.pop(x, None)
                        client.send({"type": "subscribed", "conversations": sorted(client.subs)})
                    else:  # snapshot
                        client.subs |= set(convs)
                        client.send({"type": "subscribed", "conversations": sorted(client.subs)})
                        self._scan_for_client(client, snapshot=True)
                    continue
                client.send({"type": "error", "error": f"unknown op {op!r}", "error_code": "INVALID_REQUEST"})
        finally:
            self.remove(client)
            self.log(f"ws client disconnected {peer}")

    def _scan_for_client(self, client, snapshot=True):
        """Immediate scan for one client if phone free; else just wake the loop."""
        if maint.is_on():
            client.send({"type": "error", "error_code": "MAINTENANCE", **{k: v for k, v in maint.error_body().items() if k != "error_code"}})
            return
        if self.jobs_busy_fn() or not self.phone_lock.acquire(blocking=False):
            self.request_scan()
            client.send({"type": "notice", "message": "scan deferred; will run when the service is idle"})
            return
        items = []
        try:
            workdir = os.path.join(self.base_dir, "jobs", WATCH_WORKDIR_NAME)
            os.makedirs(workdir, exist_ok=True)
            ops = wechat_ops.Ops(workdir, log_fn=lambda s: self.log(f"ws-scan {s}"))
            items = self._scan(ops)
        except Exception as e:
            self.log(f"unread on-demand scan failed: {e}")
            client.send({"type": "error", "error": "scan failed; will retry", "error_code": "INTERNAL_ERROR"})
            items = None
        finally:
            self.phone_lock.release()
        if items is not None:
            # dispatch only to this client
            matched = self._match_map(items, list(client.subs))
            for req, hit in matched.items():
                if hit == "ambiguous":
                    client.send({"type": "error", "error": "ambiguous conversation name", "conversation": req,
                                 "error_code": "CHAT_AMBIGUOUS"}); continue
                if hit is None:
                    m = {"type": "unread", "conversation": req, "unread_count": 0, "has_dot": False, "at": False, "visible": False}
                    self._log_push(client, m, client.send(m))
                    continue
                unread = int(hit.get("unread") or 0); at = bool(hit.get("at")); dot = bool(hit.get("dot")) and unread == 0
                m = _unread_msg(req, unread, at, dot)
                self._log_push(client, m, client.send(m))
                client.last[req] = (unread, at, dot)


def _unread_msg(conv, unread, at, dot):
    """2026-10-25.8: a red dot without a number (muted groups, official accounts) counts as
    unread: unread_count null + has_dot true. A numeric badge: unread_count N, has_dot false."""
    return {"type": "unread", "conversation": conv, "unread_count": (None if dot else unread),
            "has_dot": bool(dot), "at": at, "visible": True}


def auth_from_request(handler, api_key):
    """Return True if X-API-Key header or ?api_key= query matches."""
    if handler.headers.get("X-API-Key", "") == api_key:
        return True
    from urllib.parse import urlparse
    qs = parse_qs(urlparse(handler.path).query)
    vals = qs.get("api_key") or qs.get("key") or []
    return bool(vals) and vals[0] == api_key


def try_ws_upgrade(handler, hub, api_key):
    """If this is a WebSocket upgrade to /ws, complete handshake and run client loop. Return True if handled."""
    from urllib.parse import urlparse
    u = urlparse(handler.path)
    if u.path not in ("/ws", "/subscribe"):
        return False
    upgrade = (handler.headers.get("Upgrade") or "").lower()
    if upgrade != "websocket":
        handler.send_response(426)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        body = json.dumps({"error": "WebSocket upgrade required", "endpoint": "ws://<host>:8765/ws"}).encode()
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers(); handler.wfile.write(body)
        return True
    sec_key = handler.headers.get("Sec-WebSocket-Key")
    if not sec_key:
        handler.send_error(400, "Missing Sec-WebSocket-Key"); return True
    # Auth may be deferred to first message
    authed = auth_from_request(handler, api_key)
    accept = ws_proto.accept_key(sec_key)
    handler.send_response(101, "Switching Protocols")
    handler.send_header("Upgrade", "websocket")
    handler.send_header("Connection", "Upgrade")
    handler.send_header("Sec-WebSocket-Accept", accept)
    handler.end_headers()
    hub.handle_client(handler, authed_already=authed)
    return True

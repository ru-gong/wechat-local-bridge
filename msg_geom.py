"""2026-11-02: fail-closed pixel geometry of chat bubbles on a saved chat view (no device access).

Works on the half-resolution view (540x1200); every returned box is in full-resolution
pixels (1080x2400). Used for: message -> own bubble (+ quote box) mapping, per-message
evidence crops, the zoomed date-word re-read and quote ownership checks."""
import math, os, re

GEOMETRY_VERSION = "bubble-evidence-v2"
MIN_BODY_HEIGHT = 48  # full pixels; nickname runs are 24–26px on the supported layout
AMBIGUITY_MARGIN = 12.0

BG = (237, 237, 237)
TOP_SMALL = 96            # below status + title bar
LEFT_X = (79, 89)         # left bubbles start at x=78 (small)
RIGHT_X = (451, 460)      # right bubbles end at x=461 (small)
QUOTE_GAP = 22            # max blank rows between a bubble and its quote box (small px)
MIN_RUN = 6

def _cls(p):
    r, g, b = p
    if (r, g, b) == BG: return "B"
    if min(r, g, b) >= 250: return "W"
    if 219 <= r <= 229 and 219 <= g <= 229 and 219 <= b <= 229 and max(r, g, b) - min(r, g, b) <= 4: return "Q"
    if g > 200 and g - r > 50 and g - b > 50: return "G"
    return "o"

def _row_kind(row, bpp, xs):
    ks = [_cls((row[x * bpp], row[x * bpp + 1], row[x * bpp + 2])) for x in range(xs[0], xs[1] + 1)]
    # fill probe = the 4 px just inside the bubble edge (quote text starts very close to the edge)
    pk = ks[:4] if xs[0] == LEFT_X[0] else ks[-4:]
    if all(k == pk[0] for k in pk) and pk[0] in ("W", "Q", "G"): return pk[0]
    # image / card content: a 40 px stretch just inside the edge with (almost) no background pixel
    x0 = xs[0] if xs[0] == LEFT_X[0] else xs[1] - 39
    wide = [_cls((row[x * bpp], row[x * bpp + 1], row[x * bpp + 2])) for x in range(x0, x0 + 40)]
    if sum(1 for k in wide if k == "B") <= 1:
        return "Q" if sum(1 for k in wide if k == "Q") >= 30 else "I"
    return ""

def _title_bottom(rows, bpp):
    for y in range(90, 160):
        if (rows[y][5 * bpp], rows[y][5 * bpp + 1], rows[y][5 * bpp + 2]) != BG:
            return y + 1
    return 115

def _input_top(rows, bpp, h):
    y = h - 1
    while y > 600 and (rows[y][5 * bpp], rows[y][5 * bpp + 1], rows[y][5 * bpp + 2]) != BG:
        y -= 1
    return y + 1

def _runs(rows, bpp, xs, top, bottom, retain_boundary_fragments=False):
    out = []; cur = None
    for y in range(top, bottom):
        k = _row_kind(rows[y], bpp, xs)
        kk = "Q" if k == "Q" else ("X" if k else "")
        if cur and kk and cur["k"] == kk and y - cur["b"] <= (2 if kk == "Q" else 5):
            cur["b"] = y; cur["kinds"].add(k); continue
        if kk:
            cur = {"k": kk, "t": y, "b": y, "kinds": {k}}; out.append(cur)
    # A short filled body at a viewport edge is still an observed component.
    # Only the physical-inventory caller opts in; it remains unread until a
    # complete parent is seen. Normal body/nickname thresholds stay unchanged.
    return [r for r in out if r["b"] - r["t"] + 1 >= MIN_RUN or
            (retain_boundary_fragments and
             (r["k"] == "Q" or bool(r["kinds"] & {"W", "G"})) and
             (r["t"] <= top + 1 or r["b"] >= bottom - 2))]

def _x_extent(rows, bpp, y, side, w):
    r = rows[y]
    if side == "left":
        x = LEFT_X[0]
        while x < w - 1 and _cls((r[x * bpp], r[x * bpp + 1], r[x * bpp + 2])) != "B": x += 1
        # continue across glyphs: scan to the last non-background pixel before a long background stretch
        last = x; gap = 0
        while x < w - 1 and gap < 24:
            if _cls((r[x * bpp], r[x * bpp + 1], r[x * bpp + 2])) != "B": last = x; gap = 0
            else: gap += 1
            x += 1
        return 76, last + 1
    x = RIGHT_X[1]; last = x; gap = 0
    while x > 0 and gap < 24:
        if _cls((r[x * bpp], r[x * bpp + 1], r[x * bpp + 2])) != "B": last = x; gap = 0
        else: gap += 1
        x -= 1
    return last, 463

def bubbles(small_png, retain_boundary_fragments=False):
    """-> list of bubbles ordered top->bottom:
    {side, top, bottom, left, right, cut, kind, quote:{top,bottom,left,right,cut}|None}  (full-res px)"""
    from wechat_ops import _png_rows
    w, h, bpp, rows = _png_rows(small_png)
    if (w, h) != (540, 1200): return []
    # Geometry is specific to this chat layout. A list/miniprogram page (or
    # unsupported theme) must not yield invented message evidence. Messages
    # themselves are retained by callers, with geometry unavailable.
    probes = [_cls((rows[y][x*bpp], rows[y][x*bpp+1], rows[y][x*bpp+2]))
              for y in range(180, min(h-100, 1100), 25) for x in (70, 250, 470)]
    if not probes or sum(k == "B" for k in probes) / len(probes) < .20: return []
    bot = _input_top(rows, bpp, h); top = _title_bottom(rows, bpp)
    out = []
    for side, xs in (("left", LEFT_X), ("right", RIGHT_X)):
        runs = _runs(rows, bpp, xs, top, bot, retain_boundary_fragments)
        k = 0
        while k < len(runs):
            r = runs[k]
            if r["k"] == "Q":
                # orphan quote box (its bubble is above the view)
                k += 1; continue
            # a bubble cut by the top edge whose visible part is only its quote box is handled above
            b = {"side": side, "t": r["t"], "b": r["b"], "kinds": sorted(r["kinds"]),
                 "cut": r["t"] <= top + 1 or r["b"] >= bot - 2, "quote": None}
            if k + 1 < len(runs) and runs[k + 1]["k"] == "Q" and runs[k + 1]["t"] - r["b"] <= QUOTE_GAP:
                q = runs[k + 1]
                b["quote"] = {"t": q["t"], "b": q["b"], "cut": q["b"] >= bot - 2}
                k += 1
            elif r["b"] + QUOTE_GAP >= bot - 2:
                b["quote_unknown"] = True   # a quote box could hide below the view edge
            out.append(b); k += 1
    res = []
    for b in out:
        mid = (b["t"] + b["b"]) // 2
        l, r_ = _x_extent(rows, bpp, mid, b["side"], w)
        o = {"side": b["side"], "top": b["t"] * 2, "bottom": (b["b"] + 1) * 2, "left": l * 2, "right": r_ * 2,
             "cut": b["cut"], "kind": "".join(b["kinds"]), "quote": None, "quote_unknown": bool(b.get("quote_unknown"))}
        if b["quote"]:
            q = b["quote"]; qm = (q["t"] + q["b"]) // 2
            ql, qr = _x_extent(rows, bpp, qm, b["side"], w)
            o["quote"] = {"top": q["t"] * 2, "bottom": (q["b"] + 1) * 2, "left": ql * 2, "right": qr * 2, "cut": q["cut"]}
        o["geometry_version"] = GEOMETRY_VERSION
        # A dark nickname glyph run can look like an image to _row_kind.
        # Retain it as a rejected candidate so diagnostics remain inspectable;
        # never attach its crop as proof of the message below it.
        o["body_fill_rows"] = sum(
            _row_kind(rows[y], bpp, LEFT_X if b["side"] == "left" else RIGHT_X) in ("W", "G")
            for y in range(b["t"], b["b"] + 1))
        o["geometry_supported"] = (o["bottom"] - o["top"] >= MIN_BODY_HEIGHT
                                    and o["right"] - o["left"] >= 40)
        if not o["geometry_supported"]: o["geometry_reason"] = "short_label_or_fragment"
        if (retain_boundary_fragments and o["cut"] and not o["geometry_supported"]
                and o["body_fill_rows"] and o["right"] - o["left"] >= 40):
            o["inventory_boundary_fragment"] = True
        res.append(o)
    res.sort(key=lambda x: x["top"])
    return res

def _item_side(m):
    s = str(m.get("side") or "").lower()
    if s in ("left", "right"): return s
    if s: return None
    if m.get("sender") == "me": return "right"
    if m.get("sender"): return "left"
    return None


def _finite(value):
    if isinstance(value, bool): return None
    try: value = float(value)
    except (TypeError, ValueError, OverflowError): return None
    return value if math.isfinite(value) else None


def _usable_geometry(b, message_type=None):
    if not isinstance(b, dict) or b.get("geometry_version") != GEOMETRY_VERSION:
        return False
    if b.get("geometry_supported") is not True or b.get("cut"):
        return False
    vals=[_finite(b.get(k)) for k in ("left", "top", "right", "bottom")]
    if any(v is None for v in vals): return False
    left, top, right, bottom=vals
    if not (0 <= left < right <= 1080 and 192 <= top < bottom <= 2400
            and bottom-top >= MIN_BODY_HEIGHT and right-left >= 40): return False
    # Text and voice require an actual flat filled bubble, not free-standing
    # nickname glyphs. Photos/cards may be textured but still need a body area.
    if message_type in ("text", "voice") and (not set(b.get("kind", "")) & {"W", "G"}
            or type(b.get("body_fill_rows")) is not int or b["body_fill_rows"] < 12): return False
    return b.get("side") in ("left", "right")


def assign(items, bubs, y_scale=2.4, max_dist=90, source_path=None):
    """Attach only an unambiguous body match; never drop or rewrite a message.

    Coordinates are explicitly 0–1000, from the extraction contract. An
    ambiguous, missing, unsupported or off-screen position keeps the raw item
    and a diagnostic, with no crop that might be mistaken for body evidence.
    """
    idx=[]
    for i,m in enumerate(items):
        if not isinstance(m,dict) or m.get("type") in ("time","system"): continue
        m.pop("_geo",None)
        m["_geometry"]={"version":GEOMETRY_VERSION,"status":"unavailable","reason":"no_supported_body"}
        idx.append(i)
    if source_path is not None and y_scale == 2.4:
        from order_geometry import apply_inventory
        inventory_count = apply_inventory(items, bubs, source_path)
        if inventory_count is not None:return inventory_count
    n,k=len(idx),len(bubs)
    if not n or not k:return 0
    def dist(i,j):
        m=items[idx[i]];b=bubs[j]
        if not _usable_geometry(b,m.get("type")) or _item_side(m)!=b["side"]:return None
        y=_finite(m.get("y"));x=_finite(m.get("x"))
        if y is None or not 0<=y<=1000:return None
        y*=y_scale
        # A quoted box is not the center of the reply body. Do not allow a
        # quote's position to select another message's body.
        lo,hi=b["top"],b["bottom"]
        d=0 if lo<=y<=hi else min(abs(y-lo),abs(y-hi))
        if d>max_dist:return None
        if "x" in m:
            if x is None or not 0<=x<=1000:return None
            x*=1.08
            if not b["left"]-40 <= x <= b["right"]+40:return None
        return d
    costs={(i,j):dist(i,j) for i in range(n) for j in range(k)}
    INF=float("inf");SKIP=120.0
    def solve(forbidden=None):
        dp=[[INF]*(k+1) for _ in range(n+1)];bt={};dp[0][0]=0
        for i in range(n+1):
            for j in range(k+1):
                c=dp[i][j]
                if c==INF:continue
                options=[]
                if i<n:options.append((i+1,j,c+SKIP,False))
                if j<k:options.append((i,j+1,c+SKIP*.5,False))
                if i<n and j<k and (i,j)!=forbidden and costs[i,j] is not None:
                    options.append((i+1,j+1,c+costs[i,j],True))
                for ni,nj,value,matched in options:
                    if value<dp[ni][nj]:dp[ni][nj]=value;bt[ni,nj]=(i,j,matched)
        i,j=n,k;pairs=[]
        while (i,j) in bt:
            pi,pj,matched=bt[i,j]
            if matched:pairs.append((pi,pj))
            i,j=pi,pj
        return dp[n][k],list(reversed(pairs))
    score,pairs=solve();got=0
    for i,j in pairs:
        alternative,_=solve((i,j));m=items[idx[i]]
        if alternative-score<=AMBIGUITY_MARGIN:
            m["_geometry"]["reason"]="ambiguous_body_mapping";continue
        m["_geo"]=dict(bubs[j])
        m["_geometry"]={"version":GEOMETRY_VERSION,"status":"matched","candidate_index":j,
            "distance":costs[i,j],"alternative_margin":alternative-score,
            "body_text_verified":False}
        got+=1
    return got


def evidence_box(geo, pad=8, area=(192,2400), include_quote=True):
    """A supported body crop only. Geometry never proves the OCR body itself."""
    if not _usable_geometry(geo):raise ValueError("evidence_geometry_unverified")
    if type(pad)is not int or not 0<=pad<=16:raise ValueError("evidence_padding_invalid")
    top,bottom,left,right=(geo[k]for k in ("top","bottom","left","right"))
    q=geo.get("quote") if include_quote else None
    if q:
        vals=[_finite(q.get(k))for k in ("left","top","right","bottom")]
        if (any(v is None for v in vals) or q.get("cut")
                or not (0<=q["left"]<q["right"]<=1080 and bottom<=q["top"]<q["bottom"]<=2400)
                or q["top"]-bottom>QUOTE_GAP*2):raise ValueError("quote_geometry_unverified")
        bottom=max(bottom,q["bottom"]);left=min(left,q["left"]);right=max(right,q["right"])
    if not (192<=area[0]<area[1]<=2400):raise ValueError("evidence_area_invalid")
    x=max(0,int(left-pad));y=max(area[0],int(top-pad))
    width=min(1080,int(right+pad))-x;height=min(area[1],int(bottom+pad))-y
    if width<40 or height<MIN_BODY_HEIGHT:raise ValueError("evidence_crop_too_small")
    return {"x":x,"y":y,"width":width,"height":height}


def crop_status(item, *, include_quote=True):
    """Pure caller contract for image description/evidence; no UI or model I/O."""
    if not isinstance(item,dict):return {"status":"unavailable","reason":"invalid_item"}
    geometry=item.get("_geometry",{})
    if geometry.get("status")!="matched" or geometry.get("version")!=GEOMETRY_VERSION:
        return {"status":"unavailable","reason":geometry.get("reason","geometry_missing")}
    if geometry.get("mapping_kind") == "complete-text-order-inventory-v1":
        from order_geometry import validate_inventory_location
        if not validate_inventory_location(item):
            return {"status":"unavailable","reason":"order_inventory_proof_invalid"}
    if geometry.get("mapping_kind") == "physical_inventory_id":
        from read_inventory import validate_location
        if not validate_location(item):
            return {"status":"unavailable","reason":"physical_inventory_proof_invalid"}
    if not _usable_geometry(item.get("_geo"),item.get("type")):
        return {"status":"unavailable","reason":"unsupported_body_geometry"}
    try:box=evidence_box(item["_geo"],include_quote=include_quote)
    except (ValueError,KeyError,TypeError):return {"status":"unavailable","reason":"evidence_geometry_unverified"}
    return {"status":"available","box":box,"body_text_verified":False,
            "geometry_version":GEOMETRY_VERSION,"includes_quote":bool(include_quote and item["_geo"].get("quote"))}


def clipped_geometry(items,bubs,y_scale=2.4):
    """Locate uniquely supported edge fragments without changing any item.

    Vision center coordinates may miss the actual body by at most 12 full px.
    This only selects a private fragment observation, never invents its full
    text; a later screen-overlap proof is required to join a complete message.
    """
    matches=[]
    for i,m in enumerate(items):
        if not isinstance(m,dict)or m.get("type")in ("time","system"):continue
        x,y=_finite(m.get("x")),_finite(m.get("y"))
        if x is None or y is None or not 0<=x<=1000 or not 0<=y<=1000:continue
        x*=1.08;y*=y_scale;candidates=[]
        for j,b in enumerate(bubs):
            candidate={**b,"cut":False}
            if not _usable_geometry(candidate,m.get("type"))or _item_side(m)!=b["side"]:continue
            if not b["left"]<=x<=b["right"]:continue
            distance=0 if b["top"]<=y<=b["bottom"]else min(abs(y-b["top"]),abs(y-b["bottom"]))
            if distance<=12:candidates.append((j,distance))
        # Do not choose a nearby clipped frame when a complete body or another
        # candidate can explain the same raw point.
        if len(candidates)!=1:continue
        j,distance=candidates[0];b=bubs[j]
        if b.get("cut") is not True:continue
        matches.append({"index":i,"candidate_index":j,"geometry":dict(b),"point_distance_full_px":distance,
            "reason":"pixel_body_clipped_at_view_boundary","raw_preserved":True,
            "business_content_inferred":False})
    return [m for m in matches if sum(v["candidate_index"]==m["candidate_index"]for v in matches)==1]

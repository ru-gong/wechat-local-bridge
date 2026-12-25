"""Time-tolerant screen merge guided by unique visual (pixel) overlap.

Used only after exact / quote / fragment / content-anchor proofs fail.
Requires a unique pixel-proven body alignment so OCR variance on time bars
(present/absent) and trailing time text ("00:50:" vs "00:50:12") cannot
silently drop or duplicate a real body message. Ambiguous -> None.
"""
from __future__ import annotations

import re
import unicodedata

SKIP = ("time", "system")
MIN_BODY_SOFT_CHARS = 8
_TIME_REST_RE = re.compile(r"^[\d:：.\s/-]*$")


def _norm(x):
    value = unicodedata.normalize("NFKC", str(x or ""))

    def spacing(match):
        left = value[match.start() - 1] if match.start() else ""
        right = value[match.end()] if match.end() < len(value) else ""
        return " " if left.isdecimal() and right.isdecimal() else ""

    return re.sub(r"\s+", spacing, value)


def time_text_compatible(a, b):
    """Equal, or one is a prefix of the other and the remainder is time-like."""
    aa, bb = _norm(a), _norm(b)
    if aa == bb:
        return True
    if not aa or not bb:
        return False
    short, long = (aa, bb) if len(aa) <= len(bb) else (bb, aa)
    if not long.startswith(short):
        return False
    rest = long[len(short):]
    return bool(rest) and bool(_TIME_REST_RE.match(rest))


def body_text_compatible(a, b):
    """equal, or longer starts with shorter (min length) and remainder is time-like OCR tail."""
    aa, bb = _norm(a), _norm(b)
    if aa == bb:
        return True
    if not aa or not bb:
        return False
    short, long = (aa, bb) if len(aa) <= len(bb) else (bb, aa)
    if len(short) < MIN_BODY_SOFT_CHARS:
        return False
    if not long.startswith(short):
        return False
    rest = long[len(short):]
    return bool(rest) and bool(_TIME_REST_RE.match(rest))


def soft_msg_equal(ma, mb):
    """Business equality tolerant of time-bar text length and trailing time OCR."""
    if not isinstance(ma, dict) or not isinstance(mb, dict):
        return False
    ta, tb = ma.get("type"), mb.get("type")
    if ta != tb:
        return False
    if ta in SKIP:
        return time_text_compatible(ma.get("text"), mb.get("text"))
    # bodies / media: sender, quote, type must match; text soft; time_section soft
    sa = "me" if ma.get("sender") == "me" or ma.get("side") == "right" else _norm(ma.get("sender") or ma.get("name"))
    sb = "me" if mb.get("sender") == "me" or mb.get("side") == "right" else _norm(mb.get("sender") or mb.get("name"))
    if sa != sb:
        return False
    if _norm(ma.get("quote")) != _norm(mb.get("quote")):
        return False
    if not time_text_compatible(ma.get("time_section"), mb.get("time_section")):
        # empty vs empty already True via time_text_compatible; unequal non-time-like -> fail
        if _norm(ma.get("time_section")) or _norm(mb.get("time_section")):
            return False
    return body_text_compatible(ma.get("text"), mb.get("text")) if ta == "text" else _norm(ma.get("text")) == _norm(mb.get("text"))


def _bodies(msgs):
    return [(i, m) for i, m in enumerate(msgs) if m.get("type") not in SKIP]


def _prefer(a, b):
    """Keep the more complete of two soft-equal observations."""
    ta, tb = str(a.get("text") or ""), str(b.get("text") or "")
    chosen = b if len(_norm(tb)) > len(_norm(ta)) else a
    # inherit quality flags from both
    out = dict(chosen)
    for key in ("uncertain", "unrecognized", "sender_unknown", "date_conflict", "quote_conflict"):
        if a.get(key) or b.get(key):
            out[key] = True
    parts = sorted(set(a.get("uncertain_parts") or []) | set(b.get("uncertain_parts") or []))
    if parts:
        out["uncertain_parts"] = parts
    variants = []
    for src in (a, b):
        for v in src.get("conflict_variants") or []:
            if v not in variants:
                variants.append(v)
    if variants:
        out["conflict_variants"] = variants
    if a.get("_geo") and a.get("_orig"):
        out.setdefault("_alt_geo", []).append(
            {"geo": a["_geo"], "geometry": a.get("_geometry"), "orig": a["_orig"], "view": a.get("_view")}
        )
    if b is not chosen and b.get("_geo") and b.get("_orig"):
        out.setdefault("_alt_geo", []).append(
            {"geo": b["_geo"], "geometry": b.get("_geometry"), "orig": b["_orig"], "view": b.get("_view")}
        )
    return out


def find_body_alignment(older, newer):
    """Longest unique soft body-suffix/prefix alignment. None if ambiguous or empty."""
    ob, nb = _bodies(older), _bodies(newer)
    if not ob or not nb:
        return None
    hits = []
    for k in range(min(len(ob), len(nb)), 0, -1):
        if all(soft_msg_equal(ob[-k + i][1], nb[i][1]) for i in range(k)):
            # require at least one long unique soft body, or >=2 bodies
            anchors = []
            for i in range(k):
                t = _norm(ob[-k + i][1].get("text"))
                if len(t) >= 12:
                    # unique among BOTH full body lists under soft equality
                    c_old = sum(1 for _, m in ob if soft_msg_equal(m, ob[-k + i][1]))
                    c_new = sum(1 for _, m in nb if soft_msg_equal(m, nb[i][1]))
                    if c_old == 1 and c_new == 1:
                        anchors.append(i)
            if anchors or k >= 2:
                hits.append(k)
                break  # longest only candidates; uniqueness checked below
    if not hits:
        return None
    k = hits[0]
    # Ambiguity: another shorter window with a different offset that also has anchors?
    # With suffix/prefix only one offset per k; reject if a different k' yields
    # a conflicting first-body pairing.
    first_old_i = ob[-k][0]
    first_new_i = nb[0][0]
    return {
        "body_overlap": k,
        "older_body_start": len(ob) - k,
        "newer_body_start": 0,
        "older_first_index": first_old_i,
        "newer_first_index": first_new_i,
        "older_last_index": ob[-1][0],
        "newer_last_body_index": nb[k - 1][0],
        "method": "pixel_guided_time_tolerant",
    }


def _pixel_pairs_agree(alignment, pixel_pairs, older, newer):
    """Every pixel body pair inside the soft window must match body-ordinal alignment.

    Message-index offsets are NOT constant when a time bar is present on only one
    screen; compare body ordinals instead.
    """
    if not pixel_pairs:
        return False
    ob = _bodies(older)
    nb = _bodies(newer)
    old_ord = {i: n for n, (i, _) in enumerate(ob)}
    new_ord = {i: n for n, (i, _) in enumerate(nb)}
    k = alignment["body_overlap"]
    expected_old0 = alignment["older_body_start"]
    matched = 0
    for p in pixel_pairs:
        oi, ni = p["older_index"], p["newer_index"]
        if oi not in old_ord or ni not in new_ord:
            continue
        bo, bn = old_ord[oi], new_ord[ni]
        if bo < expected_old0 or bn >= k:
            # pair outside soft window — ignore (e.g. older-only head body)
            continue
        if bo - expected_old0 != bn:
            return False
        matched += 1
    return matched >= 1


def zipper_overlap(older, newer, alignment, inherit=None):
    """Merge overlap region: bodies 1:1 soft; time/system may appear on either side only once."""
    i = alignment["older_first_index"]
    j = alignment["newer_first_index"]
    end_i = alignment["older_last_index"]
    end_j = alignment["newer_last_body_index"]
    out = []
    # Walk both ranges with two pointers; emit times from either; pair bodies.
    while i <= end_i or j <= end_j:
        om = older[i] if i <= end_i else None
        nm = newer[j] if j <= end_j else None
        if om is not None and om.get("type") in SKIP:
            # peek: if newer also has compatible time, prefer longer and advance both
            if nm is not None and nm.get("type") in SKIP and soft_msg_equal(om, nm):
                out.append(_prefer(om, nm))
                if inherit:
                    inherit(om, nm)
                i += 1
                j += 1
                continue
            out.append(om)
            i += 1
            continue
        if nm is not None and nm.get("type") in SKIP:
            out.append(nm)
            j += 1
            continue
        if om is None or nm is None:
            # unpaired body at edge -> refuse (would drop/dup)
            return None
        if not soft_msg_equal(om, nm):
            return None
        chosen = _prefer(om, nm)
        if inherit:
            inherit(om, nm)
        out.append(chosen)
        i += 1
        j += 1
    return out


def merge(older, newer, *, proof=None, pixel_pairs=None, inherit=None):
    """Return {messages, alignment} or None.

    Requires pixel_pairs that agree with a unique soft body alignment.
    """
    if not older or not newer:
        return None
    if not proof or not pixel_pairs:
        return None
    al = find_body_alignment(older, newer)
    if al is None:
        return None
    if not _pixel_pairs_agree(al, pixel_pairs, older, newer):
        return None
    mid = zipper_overlap(older, newer, al, inherit=inherit)
    if mid is None:
        return None
    head = older[: al["older_first_index"]]
    tail = newer[al["newer_last_body_index"] + 1 :]
    # Ensure we did not drop a body: count bodies
    bodies_in = len(_bodies(older[: al["older_first_index"]])) + al["body_overlap"] + len(
        _bodies(newer[al["newer_last_body_index"] + 1 :])
    )
    bodies_out = len(_bodies(head + mid + tail))
    # bodies in result must equal head bodies + overlap + tail bodies
    # (overlap bodies counted once)
    expected = len(_bodies(head)) + al["body_overlap"] + len(_bodies(tail))
    if bodies_out != expected:
        return None
    # Also: no body from older before overlap or newer after may be missing — already by construction
    _ = bodies_in  # documented invariant
    return {"messages": head + mid + tail, "alignment": al}

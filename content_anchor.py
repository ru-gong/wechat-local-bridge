"""Content-level fallback alignment for two adjacent chat screens.

Used only after the pixel / exact-suffix proofs fail. An anchor is a message
whose (type, sender, time, full normalized body) is unique in BOTH screens and
whose body is long enough to be unambiguous. Short or repeated bodies (e.g.
acknowledgements, single emoji) never anchor. Every other overlapping position
must match exactly; only the single clipped edge item on each side (bottom of
the older screen, top of the newer screen) may differ, and then only with the
same sender. Anything else -> None (caller re-captures or reports a gap).
"""
MIN_ANCHOR_CHARS = 12
SKIP = ("time", "system")


def _body(sig):
    return sig[2] if len(sig) > 2 else ""


def find_alignment(older, newer, sig):
    a = [sig(m) for m in older]; b = [sig(m) for m in newer]
    cands = []
    for i, x in enumerate(a):
        if x[0] in SKIP or len(str(_body(x))) < MIN_ANCHOR_CHARS: continue
        if a.count(x) != 1 or b.count(x) != 1: continue
        cands.append((i, b.index(x)))
    results = set()
    for i, j in cands:
        if j > i: continue  # newer prefix longer than older history -> impossible
        ok = True
        for t in range(j):  # newer[:j] vs older[i-j:i]
            if b[t] == a[i-j+t]: continue
            if t == 0 and older[i-j].get("sender") == newer[0].get("sender"): continue
            ok = False; break
        if not ok: continue
        tail = len(a) - i - 1
        if j + 1 + tail > len(b): ok = False
        else:
            for t in range(tail):
                if a[i+1+t] == b[j+1+t]: continue
                if t == tail-1 and older[-1].get("sender") == newer[j+1+t].get("sender"): continue
                ok = False; break
        if ok: results.add((i, j))
    offsets = {i - j for i, j in results}
    if len(offsets) != 1: return None
    i, j = min(results, key=lambda r: r[1])
    return {"older_index": i, "newer_index": j, "method": "content_anchor",
            "anchor_chars": len(str(_body(a[i])))}


def merge(older, newer, sig, inherit=None):
    al = find_alignment(older, newer, sig)
    if al is None: return None
    i, j = al["older_index"], al["newer_index"]
    if inherit:
        for t in range(len(older) - i):
            if j + t < len(newer) and sig(older[i+t]) == sig(newer[j+t]): inherit(older[i+t], newer[j+t])
    return {"messages": older[:i] + newer[j:], "alignment": al}

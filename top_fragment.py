"""Private top-edge observations; never correct identity or publish a fragment.

The physical point can locate a cut bubble while OCR mislabels its side/name.
This helper only permits deferral until another screen contains the whole row.
It must never be used as a complete-body or cross-screen identity proof.
"""
from copy import deepcopy
import msg_geom as g

VERSION = 'private-top-edge-defer-v1'
TOP_EDGE = 230  # supported full-resolution 1080x2400 chat viewport


def locate(items, bubbles, y_scale=2.4):
    """Return one-to-one physical top fragments, preserving every raw field.

    Unlike complete-body mapping, side is deliberately not used to claim an
    identity. The raw center must be strictly within exactly one supported
    body across *both* sides, and that native pixel body must be top-clipped.
    Complete/middle/bottom bodies, media and ambiguous points remain untouched.
    """
    if g._finite(y_scale) != 2.4:
        return []
    matches = []
    for index, item in enumerate(items):
        if (not isinstance(item, dict) or item.get('type') != 'text'
                or not isinstance(item.get('text'), str) or not item['text'].strip()):
            continue
        x, y = g._finite(item.get('x')), g._finite(item.get('y'))
        if x is None or y is None or not 0 <= x <= 1000 or not 0 <= y <= 1000:
            continue
        x *= 1.08
        y *= 2.4
        candidates = []
        for candidate_index, body in enumerate(bubbles):
            if not isinstance(body, dict):
                continue
            if any(type(body.get(k)) not in (int, float)
                   for k in ('left', 'top', 'right', 'bottom')):
                continue
            if not g._usable_geometry({**body, 'cut': False}, 'text'):
                continue
            if body['left'] <= x <= body['right'] and body['top'] <= y <= body['bottom']:
                candidates.append((candidate_index, body))
        if len(candidates) != 1:
            continue
        candidate_index, body = candidates[0]
        if body.get('cut') is not True or abs(body['top'] - TOP_EDGE) > 2:
            continue
        # A second raw item at this same physical body, including a media
        # observation, makes this row's ownership ambiguous. Do not drop it.
        claims = 0
        for other in items:
            if not isinstance(other, dict) or other.get('type') in ('time', 'system'):
                continue
            ox, oy = g._finite(other.get('x')), g._finite(other.get('y'))
            if ox is None or oy is None or not 0 <= ox <= 1000 or not 0 <= oy <= 1000:
                continue
            if (body['left'] <= ox * 1.08 <= body['right']
                    and body['top'] <= oy * 2.4 <= body['bottom']):
                claims += 1
        if claims != 1:
            continue
        matches.append({
            'version': VERSION, 'index': index, 'candidate_index': candidate_index,
            'geometry': deepcopy(body), 'raw': deepcopy(item),
            'reason': 'unique_physical_top_edge_fragment_deferred',
            'raw_side': item.get('side'), 'physical_side': body['side'],
            'side_observation_differs': g._item_side(item) != body['side'],
            'defer_only': True, 'identity_verified': False,
            'body_text_verified': False, 'raw_preserved': True,
            'business_content_inferred': False, 'supplier_send_authorized': False,
        })
    return [entry for entry in matches
            if sum(other['candidate_index'] == entry['candidate_index']
                   for other in matches) == 1]

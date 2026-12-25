"""One missing boundary-body location, proven from saved frames without OCR repair.

This is a merge-only witness. It neither assigns geometry to the raw observation
nor changes its coordinates, content, quality or authority to consume/send.
"""
from copy import deepcopy
from pathlib import Path
import hashlib

VERSION = 'single-boundary-pixel-location-v1'
BAD_FLAGS = ('uncertain', 'unrecognized', 'sender_unknown', 'date_conflict',
             'quote_conflict', 'conflict_variants', 'uncertain_parts', 'cut',
             '_clipped_merge_only')
BUSINESS_FIELDS = ('type', 'side', 'sender', 'name', 'text', 'quote',
                   'time_section', 'date_checked', 'numbers_checked')


def _public(item):
    return {k: deepcopy(v) for k, v in item.items() if not k.startswith('_')}


def _identity(item):
    # No fuzzy normalization: an altered digit, date, name, quote or spacing
    # cannot be repaired by a location witness.
    return tuple(item.get(k) for k in BUSINESS_FIELDS)


def _inventory(items, full_path):
    import msg_geom as g
    path = Path(full_path)
    small = path.with_name(path.stem + '_small.png')
    if (not path.is_absolute() or any(p.is_symlink() for p in (path, small, *path.parents))
            or not path.is_file() or not small.is_file()):
        return None
    if not items or any(not isinstance(m, dict) or str(Path(m.get('_orig', '')).resolve()) != str(path.resolve()) for m in items):
        return None
    raw = [_public(m) for m in items]
    indexes = [i for i, m in enumerate(raw) if m.get('type') not in ('time', 'system')]
    if len(indexes) < 3:
        return None
    # Unknown/media variants cannot be silently skipped to equalize counts.
    for i in indexes:
        m = raw[i]
        if (m.get('type') not in ('text', 'image') or not m.get('sender')
                or any(m.get(k) for k in BAD_FLAGS if not k.startswith('_'))
                or items[i].get('_clipped_merge_only')):
            return None
        if m.get('type') == 'text' and (not isinstance(m.get('text'), str) or not m['text'].strip()):
            return None
        if g._item_side(m) not in ('left', 'right'):
            return None
        for key in ('x', 'y'):
            v = g._finite(m.get(key))
            if v is None or not 0 <= v <= 1000:
                return None
    if any(raw[a]['y'] >= raw[b]['y'] for a, b in zip(indexes, indexes[1:])):
        return None
    identities = [_identity(raw[i]) for i in indexes]
    if len({repr(v) for v in identities}) != len(identities):
        return None
    bubs = g.bubbles(str(small))
    # Only the saved top-edge fragment may lie outside the complete inventory.
    if any(b.get('cut') and b.get('top', 9999) > 232 for b in bubs):
        return None
    bodies = [b for b in bubs if g._usable_geometry(b)]
    if len(bodies) != len(indexes) or any(a['bottom'] > b['top'] for a, b in zip(bodies, bodies[1:])):
        return None
    # Recompute original location logic from actual files/public observations;
    # caller-provided _geo/_geometry cannot make this proof pass.
    placed = [{**deepcopy(m), '_orig': str(path.resolve())} for m in raw]
    g.assign(placed, bubs, source_path=str(small))
    missing = []
    anchors = 0
    for index, body in zip(indexes, bodies):
        m = placed[index]
        if g._item_side(m) != body['side'] or not g._usable_geometry(body, m.get('type')):
            return None
        if m.get('_geometry', {}).get('status') == 'matched':
            if m.get('_geo') != body:
                return None
            anchors += m['_geometry'].get('distance') == 0
        else:
            if m.get('_geometry', {}).get('reason') != 'no_supported_body':
                return None
            missing.append(index)
    if anchors < 2:
        return None
    return {'raw': raw, 'placed': placed, 'indexes': indexes, 'bodies': bodies,
            'missing': missing, 'small_sha256': hashlib.sha256(small.read_bytes()).hexdigest(),
            'full_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def prove_pair(proof, older, newer):
    """Narrow fallback: sole unmatched OLD last body == independently located NEW first.

    The caller must already have recomputed the full-field pixel proof. This
    entrypoint also does so, keeping saved/rehashed witness data non-authoritative.
    """
    import screen_overlap as s
    try:
        if not s._proof_valid(proof):
            return None
        a = _inventory(older, proof['older_path'])
        b = _inventory(newer, proof['newer_path'])
        oi, ni = len(older)-1, 0
        if not a or not b or a['missing'] != [oi] or b['missing']:
            return None
        old, new = a['raw'][oi], b['raw'][ni]
        if (old.get('type') != 'text' or new.get('type') != 'text'
                or _identity(old) != _identity(new) or old.get('quote') or new.get('quote')
                or any(old.get(k) or new.get(k) for k in BAD_FLAGS)):
            return None
        og = a['bodies'][a['indexes'].index(oi)]
        ng = b['bodies'][b['indexes'].index(ni)]
        if og.get('quote') or ng.get('quote') or ng.get('quote_unknown'):
            return None
        # Opposite view must satisfy the existing independent location proof.
        nb = s._body(b['placed'][ni], proof['newer_path'], proof['newer_overlap'])
        if nb is None:
            return None
        if not (proof['older_overlap'][0] <= og['top'] < og['bottom'] <= proof['older_overlap'][1]
                and s.AREA['left'] <= og['left'] < og['right'] <= s.AREA['right']):
            return None
        ob = {k: og[k] for k in ('side', 'left', 'right', 'top', 'bottom')}
        shifted = {**ob, 'top': ob['top']+proof['older_to_newer_dy'],
                   'bottom': ob['bottom']+proof['older_to_newer_dy']}
        if not s._translated_body_equal(shifted, nb):
            return None
        # The physical bound and exact complete identity must each be unique.
        if (sum(s._translated_body_equal(shifted, {k: x[k] for k in ob}) for x in b['bodies']) != 1
                or sum(_identity(m) == _identity(old) for m in a['raw']) != 1
                or sum(_identity(m) == _identity(new) for m in b['raw']) != 1):
            return None
        witness = {'version': VERSION, 'older_raw': a['raw'], 'newer_raw': b['raw'],
                   'older_full_sha256': a['full_sha256'], 'newer_full_sha256': b['full_sha256'],
                   'older_small_sha256': a['small_sha256'], 'newer_small_sha256': b['small_sha256'],
                   'older_bodies': a['bodies'], 'newer_bodies': b['bodies'],
                   'missing_older_index': oi, 'matched_newer_index': ni,
                   'raw_coordinates_preserved': True, 'business_content_changed': False,
                   'screen_overlap_proof_sha256': proof['proof_sha256']}
        witness['sha256'] = s._hash(witness)
        return {'older_index': oi, 'newer_index': ni, 'older_geometry': ob, 'newer_geometry': nb,
                'screen_overlap_proof_sha256': proof['proof_sha256'],
                'older_item_sha256': s._hash(older[oi]), 'newer_item_sha256': s._hash(newer[ni]),
                'geometry_rounding_max_full_px': 2, 'business_fields_equal': True,
                'location_witness': witness}
    except (ValueError, TypeError, OSError, KeyError, IndexError):
        return None


def validate_pair(pair, proof, older, newer):
    # A stored hash is not authority; re-run all image and inventory checks.
    return isinstance(pair, dict) and prove_pair(proof, older, newer) == pair

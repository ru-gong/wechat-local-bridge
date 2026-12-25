"""Pure pixel-proved truncated-body matching; no fuzzy business projection."""
from copy import deepcopy
from pathlib import Path
from screen_overlap import _proof_valid,_hash,AREA

def _fragment_public(item):
    # Only geometry/display position and the provably clipped text may differ.
    # Every sender, quote, time and unknown business/quality field stays strict.
    return {k:v for k,v in item.items()if not k.startswith('_') and k not in ('text','x','y','cut')}


def _complete_body(item,path):
    from msg_geom import GEOMETRY_VERSION,_usable_geometry,_finite,_item_side
    if not isinstance(item,dict)or item.get('type')!='text'or item.get('_clipped_merge_only'):return None
    geo=item.get('_geo');state=item.get('_geometry',{})
    if (state.get('status')!='matched' or state.get('version')!=GEOMETRY_VERSION
            or not _usable_geometry(geo,'text') or item.get('cut',False) is not False):return None
    location_limit=90
    if state.get('mapping_kind')=='complete-text-order-inventory-v1':
        from order_geometry import validate_inventory_location
        if not validate_inventory_location(item):return None
        location_limit=240
    if state.get('mapping_kind')=='physical_inventory_id':
        from read_inventory import validate_location
        if not validate_location(item):return None
    x,y=_finite(item.get('x')),_finite(item.get('y'))
    if x is None or y is None or not 0<=x<=1000 or not 0<=y<=1000:return None
    x*=1.08;y*=2.4
    distance=0 if geo['top']<=y<=geo['bottom']else min(abs(y-geo['top']),abs(y-geo['bottom']))
    if (not geo['left']-40<=x<=geo['right']+40 or distance>location_limit or _item_side(item)!=geo['side']
            or _finite(state.get('distance'))!=distance):return None
    try:
        if str(Path(item.get('_orig','')).resolve())!=path:return None
    except (TypeError,ValueError):return None
    return {k:geo[k]for k in ('side','left','right','top','bottom')}


def paired_fragments(proof,older_items,newer_items,older_bubbles,newer_bubbles):
    """Pixel-bound truncated/full text pairs, never a prefix-only anchor.

    An older bottom-cut fragment may match a complete newer observation; a
    newer top-cut fragment may match a complete older observation. All original
    raw rows stay in the returned proof. The caller stores that proof privately
    and retains the independently complete row, never reconstructs missing text.
    """
    from msg_geom import clipped_geometry
    if not _proof_valid(proof):return []
    delta=proof['older_to_newer_dy'];candidates=[]
    for fragment_side,fragments,fulls,bubbles in (
            ('older',older_items,newer_items,older_bubbles),('newer',newer_items,older_items,newer_bubbles)):
        path=proof[fragment_side+'_path'];full_side='newer'if fragment_side=='older'else'older'
        for entry in clipped_geometry(fragments,bubbles):
            i=entry['index'];fragment=fragments[i];pg=entry['geometry']
            if fragment.get('type')!='text' or fragment.get('quote'):continue
            try:
                if str(Path(fragment.get('_orig','')).resolve())!=path:continue
            except (TypeError,ValueError):continue
            text=fragment.get('text')
            if not isinstance(text,str)or len(text)<2:continue
            # Strictly tie the truncated edge to the actual shared viewport.
            # Two full pixels are the detector's half-size rounding bound.
            overlap=proof[fragment_side+'_overlap']
            if fragment_side=='older':
                if not (overlap[0]<=pg['top']<overlap[1]-48 and abs(pg['bottom']-overlap[1])<=2):continue
                translated={**pg,'top':pg['top']+delta,'bottom':pg['bottom']+delta}
            else:
                if not (abs(pg['top']-overlap[0])<=2 and overlap[0]+48<pg['bottom']<=overlap[1]):continue
                translated={**pg,'top':pg['top']-delta,'bottom':pg['bottom']-delta}
            for j,full in enumerate(fulls):
                fg=_complete_body(full,proof[full_side+'_path'])
                if fg is None or full.get('quote') or _fragment_public(fragment)!=_fragment_public(full):continue
                complete=full.get('text')
                if not isinstance(complete,str)or len(complete)<=len(text):continue
                if (fragment_side=='older' and not complete.startswith(text)
                        or fragment_side=='newer' and not complete.endswith(text)):continue
                if (fg['side']!=pg['side'] or any(abs(fg[k]-translated[k])>2 for k in ('left','right'))):continue
                if fragment_side=='older':
                    if abs(fg['top']-translated['top'])>2 or fg['bottom']<translated['bottom']+24:continue
                else:
                    if abs(fg['bottom']-translated['bottom'])>2 or fg['top']>translated['top']-24:continue
                # Both visible rectangles are fully inside the proven x field.
                if not (AREA['left']<=min(pg['left'],fg['left']) and max(pg['right'],fg['right'])<=AREA['right']):continue
                older_index,newer_index=(i,j)if fragment_side=='older'else(j,i)
                candidates.append({'older_index':older_index,'newer_index':newer_index,
                    'fragment_side':fragment_side,'complete_side':full_side,
                    'fragment_raw':dict(fragment),'complete_raw':dict(full),
                    'fragment_sha256':_hash(fragment),'complete_sha256':_hash(full),
                    'fragment_geometry':pg,'complete_geometry':fg,'point_distance_full_px':entry['point_distance_full_px'],
                    'screen_overlap_proof_sha256':proof['proof_sha256'],
                    'kind':'pixel_verified_clipped_observation_of_complete_body',
                    'raw_fragment_preserved':True,'business_fact_inferred':False,'supplier_send_authorized':False})
    # Symmetric uniqueness, including tolerance, before any caller may merge.
    return [p for p in candidates if sum(v['older_index']==p['older_index']for v in candidates)==1
            and sum(v['newer_index']==p['newer_index']for v in candidates)==1]


def merge_fragment_overlap(older,newer,sig,inherit_quality):
    """Return merged/proof or None; only ordered suffix/prefix overlap qualifies.

    A bottom fragment must still be present in older for this function; callers
    retain its private partial audit first. No matching from text alone, no new
    facts and no whole-screen/row discarded because of a percentage score.
    """
    import msg_geom,screen_overlap
    if not older or not newer:return None
    older_path=older[0].get('_orig');newer_path=newer[0].get('_orig')
    if not older_path or not newer_path:return None
    proof=screen_overlap.prove_overlap(older_path,newer_path)
    if proof is None:return None
    ob=msg_geom.bubbles(str(Path(older_path).with_name(Path(older_path).stem+'_small.png')))
    nb=msg_geom.bubbles(str(Path(newer_path).with_name(Path(newer_path).stem+'_small.png')))
    pairs=paired_fragments(proof,older,newer,ob,nb)
    by_pair={(p['older_index'],p['newer_index']):p for p in pairs}
    if not pairs:return None
    for count in range(min(len(older),len(newer)),0,-1):
        mapped=[];good=True
        for ni in range(count):
            oi=len(older)-count+ni;pair=by_pair.get((oi,ni))
            if pair is not None:mapped.append(pair)
            elif sig(older[oi])!=sig(newer[ni]):good=False;break
        if not good or not mapped:continue
        result=deepcopy(newer)
        for ni in range(count):
            oi=len(older)-count+ni;pair=by_pair.get((oi,ni))
            if pair is not None:
                if pair['complete_side']=='older':result[ni]=deepcopy(older[oi])
                result[ni].setdefault('_fragment_observation_reviews',[]).append({'proof':proof,'pair':pair})
            inherit_quality(older[oi],result[ni])
        combined=deepcopy(older[:-count])+result
        if any(m.get('_clipped_merge_only')for m in combined):return None
        return {'messages':combined,'overlap_count':count,
            'fragment_pairs':mapped,'pixel_proof':proof,'raw_fragments_preserved':True,
            'business_fact_inferred':False,'supplier_send_authorized':False}
    return None

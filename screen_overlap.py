"""Pure saved-frame overlap proof. No UI, model, network or business inference.

A short repeated OCR string is never an anchor by itself. This module proves
that a substantial unique field of pixels is the same after one vertical pan,
then identifies message bodies contained entirely in that exact shared field.
The caller must still check all sender/body/quote/time/quality fields before a
merge; the proof does not discard or reconcile any OCR disagreement.
"""
from collections import Counter,defaultdict
from pathlib import Path
import hashlib,json,struct,zlib

VERSION='saved-screen-overlap-v1'
VIEW=(1080,2400)
AREA={'left':140,'right':940,'top':230,'bottom':2200}
MIN_OVERLAP=320
MIN_UNIQUE_ROWS=64
MIN_ANCHOR_SPAN=280
MAX_PIXEL_DELTA=1  # PNG image scaling may differ by one RGB level, never text semantics.
MIN_EXACT_PIXEL_RATIO=.998
MIN_EXACT_ROW_RATIO=.90


def _hash(v):
    return hashlib.sha256(json.dumps(v,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def _image(path):
    from wechat_ops import _png_rows
    path=Path(path)
    w,h,bpp,rows=_png_rows(str(path))
    if (w,h)!=VIEW or bpp not in (3,4) or len(rows)!=h:raise ValueError('overlap_unsupported_frame')
    # Compare RGB only; alpha is irrelevant in a device screenshot.
    rgb=[]
    for row in rows:
        if len(row)!=w*bpp:raise ValueError('overlap_malformed_row')
        region=row[AREA['left']*bpp:AREA['right']*bpp]
        if bpp==4 and any(v!=255 for v in region[3::4]):raise ValueError('overlap_nonopaque_frame')
        rgb.append(region if bpp==3 else bytes(v for i,v in enumerate(region)if i%4!=3))
    return path,hashlib.sha256(path.read_bytes()).hexdigest(),rgb


def _row_signatures(rows):
    result=defaultdict(list)
    for y in range(AREA['top'],AREA['bottom']):
        line=rows[y]
        # Flat background, bubble fill, long straight borders and repeated
        # glyph rows cannot vote. Unique detailed rows locate the pan first.
        transitions=sum(line[i:i+3]!=line[i-3:i] for i in range(3,len(line),3))
        if transitions>=16:result[hashlib.sha256(line).digest()].append(y)
    return result


def prove_overlap(older_png,newer_png):
    """Return exact field proof or None. Direction: older_y + dy == newer_y."""
    try:a_path,a_sha,a=_image(older_png);b_path,b_sha,b=_image(newer_png)
    except (ValueError,OSError,IndexError,KeyError,struct.error,zlib.error):return None
    left,right=_row_signatures(a),_row_signatures(b);votes=Counter();anchors=defaultdict(list)
    for signature,old_y in left.items():
        new_y=right.get(signature,[])
        if len(old_y)==len(new_y)==1:
            delta=new_y[0]-old_y[0]
            if delta!=0:
                votes[delta]+=1;anchors[delta].append((old_y[0],new_y[0]))
    if not votes:return None
    ranked=votes.most_common();delta,count=ranked[0]
    # No competing plausible shift. Repeated short text/borders do not pass
    # even when their pixels happen to be identical at several positions.
    if delta>=0 or count<MIN_UNIQUE_ROWS or (len(ranked)>1 and ranked[1][1]>=max(8,count//10)):return None
    pairs=sorted(anchors[delta]);span=pairs[-1][0]-pairs[0][0]
    if span<MIN_ANCHOR_SPAN:return None
    top=max(AREA['top'],AREA['top']-delta);bottom=min(AREA['bottom'],AREA['bottom']-delta)
    if bottom-top<MIN_OVERLAP:return None
    bins=Counter(min(2,(old-top)*3//(bottom-top))for old,new in pairs)
    if bins[0]<16 or bins[2]<16:return None
    exact_rows=exact_pixels=0;total=(bottom-top)*(AREA['right']-AREA['left']);max_delta=0
    for y in range(top,bottom):
        old,new=a[y],b[y+delta]
        if old==new:
            exact_rows+=1;exact_pixels+=len(old)//3;continue
        for x in range(0,len(old),3):
            av,bv=old[x:x+3],new[x:x+3]
            if av==bv:exact_pixels+=1;continue
            difference=max(abs(av[k]-bv[k])for k in range(3))
            max_delta=max(max_delta,difference)
            # Every pixel in the shared field must agree. A changed digit or
            # negation cannot hide inside a high aggregate match percentage.
            if difference>MAX_PIXEL_DELTA:return None
    if exact_pixels/total<MIN_EXACT_PIXEL_RATIO or exact_rows/(bottom-top)<MIN_EXACT_ROW_RATIO:return None
    proof={'version':VERSION,'older_path':str(a_path.resolve()),'newer_path':str(b_path.resolve()),
        'older_sha256':a_sha,'newer_sha256':b_sha,'view':list(VIEW),'area':dict(AREA),
        'older_to_newer_dy':delta,'older_overlap':[top,bottom],'newer_overlap':[top+delta,bottom+delta],
        'unique_anchor_rows':count,'anchor_span':span,'anchor_bins':[bins[i]for i in range(3)],
        'anchor_pairs_sha256':_hash(pairs),'overlap_rows':bottom-top,'exact_rows':exact_rows,
        'total_pixels':total,'exact_pixels':exact_pixels,'max_pixel_delta':max_delta,
        'only_pixel_identity':True,'business_fields_equal':False,'supplier_send_authorized':False}
    proof['proof_sha256']=_hash(proof)
    return proof


def _proof_valid(proof):
    if not isinstance(proof,dict)or proof.get('version')!=VERSION:return False
    raw={k:v for k,v in proof.items()if k!='proof_sha256'}
    if _hash(raw)!=proof.get('proof_sha256'):return False
    try:
        # A digest is an audit key, not an authority. Recompute the pixel proof
        # so changing dy/bounds and then rehashing cannot forge a short anchor.
        return prove_overlap(proof['older_path'],proof['newer_path'])==proof
    except (KeyError,OSError,TypeError,ValueError):return False


def _body(item,path,overlap):
    from msg_geom import GEOMETRY_VERSION,_usable_geometry,_finite,_item_side
    if not isinstance(item,dict)or item.get('type')in ('time','system'):return None
    state=item.get('_geometry',{});geo=item.get('_geo')
    if (state.get('status')!='matched' or state.get('version')!=GEOMETRY_VERSION
            or not _usable_geometry(geo,item.get('type'))):return None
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
    distance=0 if geo['top']<=y<=geo['bottom'] else min(abs(y-geo['top']),abs(y-geo['bottom']))
    if (not geo['left']-40<=x<=geo['right']+40 or distance>location_limit
            or _item_side(item)!=geo['side'] or _finite(state.get('distance'))!=distance):return None
    try:
        if str(Path(item.get('_orig','')).resolve())!=path:return None
    except (TypeError,ValueError):return None
    if not (overlap[0]<=geo['top']<geo['bottom']<=overlap[1]
            and AREA['left']<=geo['left']<geo['right']<=AREA['right']):return None
    return {k:geo[k]for k in ('side','left','right','top','bottom')}


def _translated_body_equal(shifted,new):
    if new is None or shifted['side']!=new['side']:return False
    # Bubble bounds are detected on half-size PNGs and then multiplied by 2;
    # a one-full-pixel pan therefore produces at most 2px rounding per edge.
    # The full-size field itself was checked pixel by pixel, without this slack.
    if any(abs(shifted[k]-new[k])>2 for k in ('left','right','top','bottom')):return False
    width=max(0,min(shifted['right'],new['right'])-max(shifted['left'],new['left']))
    height=max(0,min(shifted['bottom'],new['bottom'])-max(shifted['top'],new['top']))
    intersection=width*height
    union=(shifted['right']-shifted['left'])*(shifted['bottom']-shifted['top'])+(new['right']-new['left'])*(new['bottom']-new['top'])-intersection
    return union>0 and intersection/union>=.96


def paired_geometry(proof,older_items,newer_items, *, allow_location_fallback=False):
    """Return one-to-one body candidates only; caller verifies business fields.

    Each body must be fully inside the proven shared rectangle and have the
    same bounds after translation (at most 2px half-size rounding). No item is removed or modified here.
    """
    if not _proof_valid(proof):return []
    a=[_body(m,proof['older_path'],proof['older_overlap'])for m in older_items]
    b=[_body(m,proof['newer_path'],proof['newer_overlap'])for m in newer_items]
    pairs=[];delta=proof['older_to_newer_dy']
    for i,old in enumerate(a):
        if old is None:continue
        shifted={**old,'top':old['top']+delta,'bottom':old['bottom']+delta}
        matches=[j for j,new in enumerate(b)if _translated_body_equal(shifted,new)]
        if len(matches)!=1:continue
        j=matches[0]
        if sum(_translated_body_equal({**value,'top':value['top']+delta,'bottom':value['bottom']+delta},b[j])
               for value in a if value is not None)!=1:continue
        pairs.append({'older_index':i,'newer_index':j,'older_geometry':old,'newer_geometry':b[j],
                      'screen_overlap_proof_sha256':proof['proof_sha256'],
                      'older_item_sha256':_hash(older_items[i]),'newer_item_sha256':_hash(newer_items[j]),
                      'geometry_rounding_max_full_px':2,'business_fields_equal':False})
    if allow_location_fallback and not pairs:
        from pixel_location import prove_pair
        assisted = prove_pair(proof, older_items, newer_items)
        if assisted is not None: pairs.append(assisted)
    return pairs

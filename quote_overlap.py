"""Pixel-proven same body with an edge-clipped quote. No UI/model/network.

The merge may preserve one complete body while its quote remains unresolved.
It never treats the clipped quote as the full quote or waives a body/date change.
"""
from collections import Counter
from copy import deepcopy
import re
import math
import json
import screen_overlap as s

VERSION='complete-body-clipped-quote-overlap-v1'
PENDING='引用框跨屏截断，完整引用尚待核实'
BAD=('uncertain','unrecognized','sender_unknown','uncertain_parts','date_conflict',
     'quote_conflict','conflict_variants','shared_history','forwarded','is_forwarded',
     'quote_partial','quote_partial_observation')


def _core(m):
    return tuple(m.get(k) for k in ('type','sender','side','text','time_section','shared_history'))



def _strict_public(message):
    """Identity/business/quality fields stay exact, including unknown fields.

    Avatar is a generated visual description, never an identity alias. Its two
    source observations are retained only after pixel/body/name proof succeeds.
    """
    if any(not isinstance(key, str) for key in message):
        raise ValueError('non_string_public_key')
    if 'avatar' in message and not isinstance(message['avatar'], str):
        raise ValueError('invalid_avatar_observation')
    public = {key: value for key, value in message.items()
              if not key.startswith('_') and key not in {'quote','x','y','cut','avatar'}}
    return json.dumps(public, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False)


def _quote(value):
    # Only layout whitespace and the named-quote colon are normalized. Body
    # punctuation, quantities, dates, names and negations all remain literal.
    value=str(value or '').strip()
    def space(match):
        a=value[match.start()-1] if match.start() else ''
        b=value[match.end()] if match.end()<len(value) else ''
        token=lambda x:bool(x) and (x.isdecimal() or x.isascii() and x.isalnum() or x in '零〇一二三四五六七八九十百千万亿两')
        return ' ' if token(a) and token(b) else ''
    value=re.sub(r'\s+',space,value)
    return re.sub(r'^([^:：]{1,30})：',r'\1:',value)


def quote_extends(fragment,complete):
    a,b=_quote(fragment),_quote(complete)
    if not a or not b or '?' in b:return False
    if not re.match(r'^.{1,30}:',a) or not re.match(r'^.{1,30}:',b):return False
    prefix=re.sub(r'(?:\.\.\.|…)+$','',a)
    if len(prefix)<8 or not b.startswith(prefix):return False
    token=lambda x:bool(x) and (x.isdecimal() or x.isascii() and x.isalnum() or x in '零〇一二三四五六七八九十百千万亿两')
    if len(b)>len(prefix) and token(prefix[-1]) and token(b[len(prefix)]):return False
    return True


def _exact_field(a,b,delta):
    top=max(s.AREA['top'],s.AREA['top']-delta)
    bottom=min(s.AREA['bottom'],s.AREA['bottom']-delta)
    if bottom-top<s.MIN_OVERLAP:return None
    exact_rows=exact_pixels=0;max_difference=0
    for y in range(top,bottom):
        old,new=a[y],b[y+delta]
        if old==new:exact_rows+=1;exact_pixels+=len(old)//3;continue
        for x in range(0,len(old),3):
            p,q=old[x:x+3],new[x:x+3]
            if p==q:exact_pixels+=1;continue
            diff=max(abs(p[k]-q[k]) for k in range(3))
            if diff>s.MAX_PIXEL_DELTA:return None
            max_difference=max(max_difference,diff)
    total=(bottom-top)*(s.AREA['right']-s.AREA['left'])
    if exact_pixels/total<s.MIN_EXACT_PIXEL_RATIO or exact_rows/(bottom-top)<s.MIN_EXACT_ROW_RATIO:return None
    return {'older_to_newer_dy':delta,'older_overlap':[top,bottom],
        'newer_overlap':[top+delta,bottom+delta],'exact_rows':exact_rows,
        'overlap_rows':bottom-top,'exact_pixels':exact_pixels,'total_pixels':total,
        'max_pixel_delta':max_difference}


def _field(older_path,newer_path):
    try:op,oh,a=s._image(older_path);np,nh,b=s._image(newer_path)
    except (ValueError,OSError,IndexError,KeyError,TypeError):return None
    left,right=s._row_signatures(a),s._row_signatures(b);votes=Counter();anchors={}
    for signature,old in left.items():
        new=right.get(signature,[])
        if len(old)==len(new)==1 and new[0]<old[0]:
            dy=new[0]-old[0];votes[dy]+=1;anchors.setdefault(dy,[]).append(old[0])
    # This bridge has an independently exact long body plus two corresponding
    # quote geometries. Still require multiple detailed pixel rows, then test
    # every plausible negative shift across the whole shared field.
    candidates=[dy for dy,count in votes.items() if count>=16]
    proofs=[p for dy in candidates if (p:=_exact_field(a,b,dy)) is not None]
    if len(proofs)!=1:return None
    p=proofs[0];dy=p['older_to_newer_dy'];ys=anchors[dy]
    p.update(version=VERSION,older_path=str(op.resolve()),newer_path=str(np.resolve()),
        older_sha256=oh,newer_sha256=nh,view=list(s.VIEW),area=dict(s.AREA),
        unique_anchor_rows=votes[dy],anchor_span=max(ys)-min(ys),
        tested_negative_shifts=sorted(candidates),unique_valid_negative_shift=True,
        only_pixel_identity=True,business_fields_equal=False,supplier_send_authorized=False)
    p['proof_sha256']=s._hash(p)
    return p


def prove_pair(old,new,older_items,newer_items):
    try:
        if _strict_public(old) != _strict_public(new):return None
    except (ValueError,TypeError):return None
    if (old.get('type')!='text' or new.get('type')!='text'
            or not isinstance(old.get('text'),str) or len(old['text'])<6
            or not old.get('sender') or _core(old)!=_core(new)
            or any(m.get('_clipped_merge_only') or m.get('cut') is True for m in (old,new))
            or sum(_core(m)==_core(old) for m in older_items)!=1
            or sum(_core(m)==_core(new) for m in newer_items)!=1
            or any(m.get(k) for m in (old,new) for k in BAD)
            or any(m.get(k) is False for m in (old,new) for k in ('date_checked','numbers_checked'))):return None
    og,ng=old.get('_geo',{}),new.get('_geo',{})
    oq,nq=og.get('quote'),ng.get('quote')
    if (not isinstance(oq,dict) or not isinstance(nq,dict)
            or oq.get('cut') is not True or nq.get('cut') is not False
            or og.get('cut') is not False or ng.get('cut') is not False
            or og.get('quote_unknown') or ng.get('quote_unknown')
            or not old.get('quote') or new.get('quote') and not quote_extends(old['quote'],new['quote'])):return None
    p=_field(old.get('_orig'),new.get('_orig'))
    if not p:return None
    a=s._body(old,p['older_path'],p['older_overlap']);b=s._body(new,p['newer_path'],p['newer_overlap'])
    if not a or not b:return None
    dy=p['older_to_newer_dy'];shifted={**a,'top':a['top']+dy,'bottom':a['bottom']+dy}
    if not s._translated_body_equal(shifted,b):return None
    try:
        # Partial quote reaches the old viewport edge, while the newer quote
        # is a complete box directly below this same complete body.
        if (any(type(q[k]) not in (int,float) or not math.isfinite(q[k]) for q in (oq,nq) for k in ('top','bottom','left','right'))
                or abs(oq['left']-nq['left'])>2 or abs(oq['right']-nq['right'])>2
                or abs(oq['top']+dy-nq['top'])>2
                or not 0<oq['top']-og['bottom']<=30 or not 0<nq['top']-ng['bottom']<=30
                or not s.AREA['bottom']-2<=oq['bottom']<=s.AREA['bottom']+2
                or not p['older_overlap'][0]<=oq['top']<s.AREA['bottom']
                or s.AREA['bottom']-oq['top']<40
                or not s.AREA['top']<=nq['top']<nq['bottom']<s.AREA['bottom']-2
                or not nq['bottom']>s.AREA['bottom']+dy
                or not s.AREA['left']<=oq['left']<oq['right']<=s.AREA['right']):return None
    except (KeyError,TypeError,ValueError):return None
    return {'version':VERSION,'pixel_proof':p,'older_raw':deepcopy(old),'newer_raw':deepcopy(new),
        'older_raw_sha256':s._hash(old),'newer_raw_sha256':s._hash(new),
        'body_sender_time_equal':True,'strict_public_fields_equal':True,
        'avatar_description_observations':{'older':old.get('avatar'), 'newer':new.get('avatar'),
            'used_for_identity':False,'alias_created':False},
        'full_quote_verified':False,
        'status':'awaiting_full_quote_read','raw_preserved':True,'business_fact_inferred':False}


def mark_pending(message,proof):
    message['_quote_overlap_review']=deepcopy(proof)
    message['quote_partial']=True
    message['quote_partial_observation']={'older_visible_quote':proof['older_raw'].get('quote',''),
        'newer_visible_quote':proof['newer_raw'].get('quote',''),'complete_quote_verified':False,
        'pixel_proof_sha256':proof['pixel_proof']['proof_sha256']}
    # Do not emit the clipped observation as a completed quotation.
    message.pop('quote',None)
    message['uncertain']=True
    message['uncertain_parts']=list(dict.fromkeys([*(message.get('uncertain_parts') or []),PENDING]))


def reconcile(message,read_quote):
    """One existing bounded complete-box reread, no retry loop.

    A missing/incompatible result keeps an explicit partial observation while
    the complete body survives. No unrelated quality flag is cleared.
    """
    proof=message.get('_quote_overlap_review')
    if not proof or proof.get('version')!=VERSION:return False
    if proof.get('status')!='awaiting_full_quote_read':return True
    source=proof['newer_raw'];result=''
    try:result=str(read_quote(source['_orig'],source['_geo']) or '').strip()
    except Exception:pass
    original=source.get('quote','')
    okay=quote_extends(proof['older_raw'].get('quote',''),result)
    if original:okay=okay and _quote(result)==_quote(original)
    proof['complete_box_read']=result
    if okay:
        message['quote']=result;message.pop('quote_partial',None);message.pop('quote_partial_observation',None)
        parts=[p for p in message.get('uncertain_parts',[]) if p!=PENDING]
        if parts:message['uncertain_parts']=parts
        else:message.pop('uncertain_parts',None)
        if not parts and not any(message.get(k) for k in BAD if k not in ('uncertain','uncertain_parts')):
            message.pop('uncertain',None)
        proof.update(status='complete_visible_quote_verified',full_quote_verified=True)
    else:
        proof.update(status='quote_partial_unresolved',full_quote_verified=False)
    return True

"""Single bounded visual check before removing an alleged quote.

Geometry only chooses a crop. Text identity and explicit visible quote absence
must come from that crop; a failed read preserves the original observation.
"""
from copy import deepcopy
from pathlib import Path
import hashlib,json,struct
VERSION='exact-body-quote-absence-visual-v1'
PENDING='引用归属尚未核实'

def _hash(v):return hashlib.sha256(json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def _public(m):return {k:deepcopy(v)for k,v in m.items()if not k.startswith('_')}

def prepare(m):
 import msg_geom as g
 if m.get('_quote_absence_review')is not None:return None
 if (m.get('type')!='text'or not isinstance(m.get('text'),str)or not m['text']
     or not isinstance(m.get('quote'),str)or not m['quote']):return None
 geo=m.get('_geo',{})
 if (geo.get('cut')is not False or geo.get('quote')or geo.get('quote_unknown')
     or g.crop_status(m,include_quote=False).get('status')!='available'):return None
 try:
  p=Path(m['_orig']);data=p.read_bytes()
  if (not p.is_absolute()or p.is_symlink()or data[:8]!=b'\x89PNG\r\n\x1a\n'
      or struct.unpack('>II',data[16:24])!=(1080,2400)):return None
  if geo['top']<232 or geo['bottom']+80>2200:return None
  x=max(0,min(144,int(geo['left']-8)));right=min(1080,max(1008,int(geo['right']+8)))
  y=max(232,int(geo['top']-8));bottom=min(2200,int(geo['bottom']+120))
  raw=_public(m)
  return {'version':VERSION,'raw_observation':raw,'raw_observation_sha256':_hash(raw),
   'source_image':str(p.resolve()),'source_image_sha256':hashlib.sha256(data).hexdigest(),
   'geometry':deepcopy(geo),'crop_box':{'x':x,'y':y,'width':right-x,'height':bottom-y},
   'status':'prepared','business_content_inferred':False}
 except (ValueError,TypeError,OSError,KeyError,struct.error):return None

def unresolved(m,receipt,reason):
 review=deepcopy(receipt or {'version':VERSION,'raw_observation':_public(m),'raw_observation_sha256':_hash(_public(m))})
 review.update(status='unresolved',reason=reason)
 m['_quote_absence_review']=review;m['uncertain']=True
 m['uncertain_parts']=list(dict.fromkeys([*(m.get('uncertain_parts')or[]),PENDING]))
 return False

def apply(m,receipt,result):
 review=deepcopy(receipt);review['visual_result']=deepcopy(result)
 try:
  path=Path(review['source_image']);same_source=hashlib.sha256(path.read_bytes()).hexdigest()==review['source_image_sha256']
  okay=(same_source and _hash(_public(m))==review['raw_observation_sha256']
   and review['raw_observation_sha256']==_hash(review['raw_observation'])
   and isinstance(result,dict)and isinstance(result.get('body_text'),str)
   and result['body_text'].strip()==review['raw_observation']['text']
   and result.get('complete_body_visible')is True and result.get('quote_present')is False
   and result.get('uncertain')is False)
 except (ValueError,TypeError,OSError,KeyError):okay=False
 if not okay:return unresolved(m,review,'exact_body_or_quote_absence_not_verified')
 m['_quote_removed']=m.pop('quote');m['_quote_ownership_review']='exact_body_and_absent_quote_visual_review'
 review['status']='verified_absent_quote';review['removed_quote']=m['_quote_removed']
 m['_quote_absence_review']=review
 # Other date, quantity or identity uncertainty is never cleared.
 return True

def validates_removed_projection(item,raw):
 """Location-proof adapter for this exact source-bound, visually checked edit."""
 try:
  r=item.get('_quote_absence_review',{});result=r.get('visual_result',{});geo=r['geometry']
  p=Path(item['_orig']);data=p.read_bytes()
  x=max(0,min(144,int(geo['left']-8)));right=min(1080,max(1008,int(geo['right']+8)))
  y=max(232,int(geo['top']-8));bottom=min(2200,int(geo['bottom']+120))
  box={'x':x,'y':y,'width':right-x,'height':bottom-y}
  return (r.get('version')==VERSION and r.get('status')=='verified_absent_quote'
   and r.get('business_content_inferred')is False
   and _hash(r.get('raw_observation'))==r.get('raw_observation_sha256')==_hash(raw)
   and r.get('source_image')==str(p.resolve())and r.get('source_image_sha256')==hashlib.sha256(data).hexdigest()
   and r.get('geometry')==item.get('_geo')and r.get('crop_box')==box
   and geo['top']>=232 and bottom-geo['bottom']>=80
   and not item.get('quote')and r.get('removed_quote')==raw.get('quote')==item.get('_quote_removed')
   and isinstance(result.get('body_text'),str)and result['body_text'].strip()==raw.get('text')
   and result.get('complete_body_visible')is True and result.get('quote_present')is False and result.get('uncertain')is False)
 except (ValueError,TypeError,OSError,KeyError):return False

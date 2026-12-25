"""Complete text inventory geometry, with replayable local image-bound proof.

Never repairs text, date, quantity, sender or coordinates. Non-complete or
ambiguous inventories stay on the existing conservative per-point route.
"""
from copy import deepcopy
from pathlib import Path
import hashlib,json,math
VERSION='complete-text-order-inventory-v1'
MAX_DISTANCE=240

def _hash(value):
 return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def _public(item):
 if not isinstance(item,dict) or any(not isinstance(k,str) for k in item):raise ValueError('invalid_raw_item')
 return {k:deepcopy(v) for k,v in item.items() if not k.startswith('_')}

def _image(path):
 p=Path(path)
 if not p.is_absolute() or any(x.is_symlink() for x in (p,*p.parents)) or not p.is_file():raise ValueError('unsafe_source_image')
 return p.resolve(),hashlib.sha256(p.read_bytes()).hexdigest()

def _pairs(items,bubs):
 import msg_geom as g
 indexed=[(i,m)for i,m in enumerate(items)if m.get('type')not in('time','system')]
 bodies=[(j,b)for j,b in enumerate(bubs)if g._usable_geometry(b)]
 # Scope is full text-only inventories. Unsupported/media bodies cannot be
 # silently skipped to manufacture equal cardinality.
 if len(indexed)<2 or len(indexed)!=len(bodies):return None
 if any(m.get('type')!='text' or not isinstance(m.get('text'),str)or not m['text'].strip()
        or not isinstance(m.get('sender'),str)or not m['sender'].strip()or m.get('sender_unknown')
        or m.get('cut') or m.get('_clipped_merge_only')for _,m in indexed):return None
 if any(not g._usable_geometry(b,'text')for _,b in bodies):return None
 if any(bodies[n-1][1]['bottom']>bodies[n][1]['top']for n in range(1,len(bodies))):return None
 identities=[_hash({k:m.get(k)for k in('type','side','sender','name','text','quote')})for _,m in indexed]
 if len(set(identities))!=len(identities):return None
 positions=[];pairs=[];anchors=0
 for (i,m),(j,b)in zip(indexed,bodies):
  if type(m.get('x'))not in(int,float)or type(m.get('y'))not in(int,float):return None
  x,y=g._finite(m.get('x')),g._finite(m.get('y'))
  if x is None or y is None or not 0<=x<=1000 or not 0<=y<=1000:return None
  x*=1.08;y*=2.4
  if positions and y<=positions[-1]:return None
  positions.append(y)
  if g._item_side(m)!=b['side']or not b['left']<=x<=b['right']:return None
  distance=0 if b['top']<=y<=b['bottom']else min(abs(y-b['top']),abs(y-b['bottom']))
  if distance>MAX_DISTANCE:return None
  anchors+=distance==0
  pairs.append({'item_index':i,'candidate_index':j,'distance':distance,'geometry':deepcopy(b)})
 if anchors<2:return None
 return pairs

def apply_inventory(items,bubs,source_path):
 """Return matched count, or None without mutation when prerequisites fail."""
 try:
  pairs=_pairs(items,bubs)
  if not pairs:return None
  small,small_sha=_image(source_path)
  originals={str(m.get('_orig',''))for m in items if m.get('type')not in('time','system')}
  if len(originals)!=1:return None
  orig,orig_sha=_image(originals.pop())
  if small.parent!=orig.parent or small.stem!=orig.stem+'_small':return None
  # Recompute inventory from the actual passed image, not caller metadata.
  import msg_geom as g
  if g.bubbles(str(small))!=bubs:return None
  raw=[_public(m)for m in items]
  proof={'version':VERSION,'source_small':str(small),'small_sha256':small_sha,
    'source_full':str(orig),'full_sha256':orig_sha,'raw_items':raw,'bubbles':deepcopy(bubs),
    'pairs':pairs,'raw_items_sha256':_hash(raw),'bubbles_sha256':_hash(bubs),
    'raw_coordinates_preserved':True,'business_content_inferred':False}
  proof['sha256']=_hash(proof)
 except (ValueError,TypeError,OSError,KeyError):return None
 for p in pairs:
  m=items[p['item_index']];m['_geo']=deepcopy(p['geometry'])
  m['_geometry']={'version':g.GEOMETRY_VERSION,'status':'matched','candidate_index':p['candidate_index'],
    'distance':p['distance'],'body_text_verified':False,'mapping_kind':VERSION,
    'order_mapping':deepcopy(proof),'selected_item_index':p['item_index']}
 return len(pairs)

def _same_capture(current,raw,item=None):
 # These fields are added by the existing date/quality pass after screen
 # extraction. They do not relabel a body; any changed original field or new
 # business/unknown field still invalidates this location proof.
 if item is not None and raw.get('quote') and not current.get('quote'):
  from quote_absence_review import validates_removed_projection
  if validates_removed_projection(item,raw):
   current=deepcopy(current);current['quote']=raw['quote']
 annotations={'time_section','date_checked','numbers_checked','uncertain','uncertain_parts',
              'date_conflict','quote_conflict','conflict_variants','shared_history'}
 return (_hash({k:current.get(k) for k in raw})==_hash(raw)
         and set(current)-set(raw)<=annotations)

def validate_inventory_location(item):
 """Recompute original image inventory and mapping before trusting >90px."""
 import msg_geom as g
 try:
  state=item.get('_geometry',{});p=state.get('order_mapping',{})
  if (state.get('mapping_kind')!=VERSION or p.get('version')!=VERSION
      or p.get('raw_coordinates_preserved')is not True or p.get('business_content_inferred')is not False):return False
  raw={k:v for k,v in p.items()if k!='sha256'}
  if _hash(raw)!=p.get('sha256')or _hash(p['raw_items'])!=p['raw_items_sha256']or _hash(p['bubbles'])!=p['bubbles_sha256']:return False
  small,small_sha=_image(p['source_small']);orig,orig_sha=_image(p['source_full'])
  if small_sha!=p['small_sha256']or orig_sha!=p['full_sha256']or str(Path(item.get('_orig','')).resolve())!=str(orig):return False
  if small.parent!=orig.parent or small.stem!=orig.stem+'_small':return False
  bubs=g.bubbles(str(small))
  if bubs!=p['bubbles']or _pairs(p['raw_items'],bubs)!=p['pairs']:return False
  index=state.get('selected_item_index')
  if type(index)is not int or not 0<=index<len(p['raw_items'])or not _same_capture(_public(item),p['raw_items'][index],item):return False
  pairs=[x for x in p['pairs']if x['item_index']==index]
  if len(pairs)!=1:return False
  pair=pairs[0]
  return (item.get('_geo')==pair['geometry']and state.get('candidate_index')==pair['candidate_index']
    and type(state.get('distance'))in(int,float)and state['distance']==pair['distance']
    and state.get('body_text_verified')is False and state.get('status')=='matched'
    and state.get('version')==g.GEOMETRY_VERSION)
 except (ValueError,TypeError,OSError,KeyError,IndexError):return False

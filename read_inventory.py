"""Image-bound physical slots for one read pilot; no OCR/model/UI/network calls.

IDs locate a body, its nickname band and its attached quote. They do not verify
recognized characters. Canonical centers are explicitly pixel-derived, never
claimed to be model coordinates. The unmodified screenshots remain the source.
"""
from copy import deepcopy
from pathlib import Path
import hashlib,json,os,re,struct,zlib,binascii
VERSION='physical_inventory_id'
QUOTE_UNKNOWN='引用区域在屏幕下沿，是否存在完整引用尚未核对'
TOP_EDGE_UNREAD='消息单元顶部组件未完整观察，整条仅作边缘观察并等待独立完整读取'
VISIBLE_NICKNAME_UNREAD='昵称区域可见，但原识别未提供昵称；发送人尚未核实'
import settings
def _pilot_conversations():
  return settings.inventory_read_conversations()
GUTTER=96
BODY_TYPES={'text','voice','image','file','other'}
_DETECT_CACHE={}
_VIEWPORT_CACHE={}
_MARKER_COMPONENT_CACHE={}
FONT={
 '0':['111','101','101','101','111'],'1':['010','110','010','010','111'],
 '2':['111','001','111','100','111'],'3':['111','001','111','001','111'],
 '4':['101','101','111','001','001'],'5':['111','100','111','001','111'],
 '6':['111','100','111','101','111'],'7':['111','001','010','010','010'],
 '8':['111','101','111','101','111'],'9':['111','101','111','001','111'],
 'B':['110','101','110','101','110'],'N':['1001','1101','1011','1001','1001'],
 'Q':['1110','1010','1010','1110','0011'],'G':['111','100','101','101','111']}

def digest(v):return hashlib.sha256(json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def filehash(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def safe(p):
 p=Path(p)
 if not p.is_absolute() or any(q.is_symlink()for q in(p,*p.parents)) or not p.is_file():raise ValueError('inventory_unsafe_source')
 return p

def _write(path,data):
 fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
 with os.fdopen(fd,'wb')as f:f.write(data);f.flush();os.fsync(f.fileno())

def detect(small,partition_centers=False):
 import msg_geom as g
 small=safe(small)
 if not small.name.endswith('_small.png'):raise ValueError('inventory_source_name')
 full=safe(small.with_name(small.name[:-10]+'.png'))
 small_sha,full_sha=filehash(small),filehash(full)
 key=(str(small),str(full),small_sha,full_sha,bool(partition_centers))
 if key in _DETECT_CACHE:return deepcopy(_DETECT_CACHE[key])
 bubs=g.bubbles(str(small),retain_boundary_fragments=True)
 bodies=[b for b in bubs if b.get('geometry_supported')or b.get('inventory_boundary_fragment')]
 if not bodies or len(bodies)>40:raise ValueError('inventory_body_bounds')
 if any(a['bottom']>b['top']for a,b in zip(bodies,bodies[1:])):raise ValueError('inventory_overlapping_bodies')
 from wechat_ops import _png_rows
 pixels=_png_rows(str(full));sw,sh,sbpp,srows=_png_rows(str(small))
 for w,h,bpp,rows in(pixels,(sw,sh,sbpp,srows)):
  if bpp not in(3,4)or bpp==4 and any(a!=255 for row in rows for a in row[3::4]):raise ValueError('inventory_unsupported_alpha')
 orphan_quotes=[]
 for side,xs in(('left',g.LEFT_X),('right',g.RIGHT_X)):
  for run in g._runs(srows,sbpp,xs,g._title_bottom(srows,sbpp),g._input_top(srows,sbpp,sh),retain_boundary_fragments=True):
   if run['k']!='Q':continue
   top,bottom=run['t']*2,(run['b']+1)*2
   if any(b['side']==side and b.get('quote')and b['quote']['top']<=top and bottom<=b['quote']['bottom']for b in bodies):continue
   if top>g._title_bottom(srows,sbpp)*2+2:raise ValueError('inventory_unowned_visible_quote')
   left,right=g._x_extent(srows,sbpp,(run['t']+run['b'])//2,side,sw)
   orphan_quotes.append({'side':side,'top':top,'bottom':bottom,'left':left*2,'right':right*2,
    'cut_top':True,'cut_bottom':run['b']>=g._input_top(srows,sbpp,sh)-2,'reason':'top_edge_quote_with_body_offscreen'})
 viewport_top=g._title_bottom(srows,sbpp)*2;viewport_bottom=_full_input_bottom(pixels)
 slots=[];gaps=[];previous_end=max([q['bottom']for q in orphan_quotes],default=None);end=max([viewport_top]+[q['bottom']for q in orphan_quotes])
 if len(orphan_quotes)>1:raise ValueError('inventory_ambiguous_orphan_quote_parents')
 for index,q in enumerate(orphan_quotes):
  # No fabricated body, name or quoted text. This physical placeholder joins
  # the same ordered/deferred parent inventory and must later be completed.
  quote={'id':f'QE{index+1:02d}','box':[q[k]for k in('left','top','right','bottom')],'cut':True}
  slots.append({'id':f'E{index+1:02d}','side':q['side'],'body_box':None,'body_unobserved':True,
   'nickname':None,'nickname_component':None,'nickname_signature':None,'nickname_edge_observation':None,
   'quote':quote,'body_cut':True,'quote_unknown':False,
   'component_coverage':{'body':'unobserved_quote_parent','nickname':'unobserved','quote':'top_cut','viewport_top':viewport_top},
   'geometry':{'side':q['side'],'body_unobserved':True,'geometry_supported':False,'quote':deepcopy(q)},
   'orphan_quote_observation':deepcopy(q)})
 for i,b in enumerate(bodies):
  bid=f'B{i+1:02d}';requested_head=max(b['top']-86,previous_end if previous_end is not None else b['top']-86);head=max(requested_head,viewport_top)
  body_top_cut=bool(b.get('cut')and b['top']<=viewport_top+2)
  nickname_top_unobserved=b['side']=='left'and requested_head<viewport_top
  nickname_edge=({'requested_box':[152,requested_head,940,b['top']],'visible_box':[152,head,940,b['top']],
    'viewport_top':viewport_top,'source_formula':'max(previous_visible_component_end, body_top - 86) intersect viewport',
    'coverage':'required_region_not_fully_observed','usable_nickname_id':False}if nickname_top_unobserved else None)
  nickname=None if b['side']=='right'or body_top_cut or nickname_top_unobserved else {'id':f'N{i+1:02d}','box':[152,head,940,b['top']]}
  nickname_component=_nickname_component(pixels,b,head,slots)if nickname else None
  gap_end=head if nickname or nickname_edge else b['top']
  if gap_end-end>=24:gaps.append({'id':f'G{i:02d}','before':bid,'box':[140,end,940,gap_end]})
  quote=b.get('quote')
  slots.append({'id':bid,'side':b['side'],'body_box':[b[k]for k in('left','top','right','bottom')],
    'nickname':nickname,'quote':({'id':f'Q{i+1:02d}','box':[quote[k]for k in('left','top','right','bottom')],'cut':bool(quote.get('cut'))}if quote else None),
    'nickname_edge_observation':nickname_edge,'component_coverage':{'body':'top_cut'if body_top_cut else('bottom_cut'if b.get('cut')else'complete'),
      'nickname':'not_required'if b['side']=='right'else('top_unobserved'if body_top_cut or nickname_top_unobserved else'visible_region'),
      'quote':'unknown'if b.get('quote_unknown')else('cut'if(quote or{}).get('cut')else('visible_region'if quote else'none')),'viewport_top':viewport_top},
    'body_cut':bool(b.get('cut')),'quote_unknown':bool(b.get('quote_unknown')),'geometry':deepcopy(b),
    'nickname_component':nickname_component,'nickname_signature':nickname_component.get('signature')if nickname_component else None})
  end=max(b['bottom'],(quote or{}).get('bottom',0));previous_end=end
 if viewport_bottom-end>=24:gaps.append({'id':f'G{len(bodies):02d}','before':'END','box':[140,end,940,viewport_bottom]})
 nonbody_candidates=[]
 for b in bubs:
  if b.get('geometry_supported')or b.get('inventory_boundary_fragment'):continue
  owner=next((x['nickname']['id']for x in slots if x['nickname']and x['side']==b['side']and x['nickname']['box'][1]<=b['top']and b['bottom']<=x['nickname']['box'][3]),None)
  edge_owner=next((x['id']for x in slots if x['nickname_edge_observation']and x['side']==b['side']and x['nickname_edge_observation']['visible_box'][0]<=b['left']<b['right']<=x['nickname_edge_observation']['visible_box'][2]and x['nickname_edge_observation']['visible_box'][1]<=b['top']and b['bottom']<=x['nickname_edge_observation']['visible_box'][3]),None)
  if owner and edge_owner:raise ValueError('inventory_ambiguous_nickname_region')
  if not owner and not edge_owner and not b.get('cut'):raise ValueError('inventory_unmapped_visible_region')
  nonbody_candidates.append({'geometry':deepcopy(b),'nickname_owner':owner,'nickname_edge_owner':edge_owner,'edge':bool(b.get('cut')or edge_owner)})
 partition_fields={}
 if partition_centers:
  import read_input_board
  parent_gaps=deepcopy(gaps);gaps,gap_partitions=read_input_board.partition_center_gaps(parent_gaps,full.read_bytes())
  partition_fields={'gap_partition_policy':'ordered_center_components_v1','parent_gaps':parent_gaps,'gap_partitions':gap_partitions}
 result={**partition_fields,'version':VERSION,'source_small':str(small),'source_full':str(full),'small_sha256':small_sha,'full_sha256':full_sha,
         'slots':slots,'gaps':gaps,'viewport_bottom':viewport_bottom,'orphan_quotes':orphan_quotes,'nonbody_candidates':nonbody_candidates,'detector_version':g.GEOMETRY_VERSION,'body_text_verified':False,'sender_text_verified':False}
 if len(_DETECT_CACHE)>=8:_DETECT_CACHE.clear()
 _DETECT_CACHE[key]=deepcopy(result)
 return result

def _nickname_component(pixels,body,head,previous):
 """Name glyphs and their physical owner; a search ROI is not an identity.
 All non-background pixels in the visible search band are accounted for.
 Extra pixels may only belong to a recorded preceding physical component;
 the existing two-pixel half-resolution rounding bound is not a text waiver.
 """
 w,h,bpp,rows=pixels;bottom=int(body['top']);start=max(head,bottom-60);stop=bottom-6
 if(w,h)!=(1080,2400):raise ValueError('inventory_full_dimensions')
 ink=[];padding=[];owners=[]
 for parent in previous:
  if parent['body_box']is not None:owners.append((parent['id'],'body',parent['body_box']))
  if parent.get('quote'):owners.append((parent['id'],'quote',parent['quote']['box']))
 for y in range(head,stop):
  for x in range(152,940):
   rgb=tuple(rows[y][x*bpp:x*bpp+3])
   if rgb==(237,237,237):continue
   if y>=start:ink.append((x,y,*rgb));continue
   hits=[(pid,kind)for pid,kind,box in owners if box[0]-2<=x<box[2]+2 and box[1]-2<=y<box[3]+2]
   if len(hits)!=1:return {'complete':False,'reason':'unowned_nonbackground_name_padding','search_box':[152,head,940,bottom]}
   padding.append((x,y,*rgb,*hits[0]))
 if len(ink)<8:return {'complete':False,'reason':'name_glyph_unobserved','search_box':[152,head,940,bottom]}
 left=min(v[0]for v in ink);top=min(v[1]for v in ink);right=max(v[0]for v in ink)+1;end=max(v[1]for v in ink)+1
 if left<=152 or right>=940 or top<=start or end>=stop:return {'complete':False,'reason':'name_glyph_touches_observation_boundary','search_box':[152,head,940,bottom]}
 raw=b''.join(bytes(rows[y][x*bpp+k]for x in range(left,right)for k in range(3))for y in range(top,end))
 return {'complete':True,'glyph_box':[left,top,right,end],'glyph_sha256':hashlib.sha256(raw).hexdigest(),
  'signature':digest([(x-left,y-top,r,g,b)for x,y,r,g,b in ink]),'search_box':[152,head,940,bottom],
  'padding_nonbackground_count':len(padding),'padding_ownership_sha256':digest(padding),
  'padding_owners':[list(v)for v in sorted(set((v[-2],v[-1])for v in padding))],
  'name_text_verified':False,'ownership':'visible_glyphs_belong_to_following_physical_body'}

def nickname_signature(pixels,body,head):
 w,h,bpp,rows=pixels;bottom=int(body['top']);ink=[]
 if(w,h)!=(1080,2400):raise ValueError('inventory_full_dimensions')
 for y in range(max(230,head,bottom-60),max(230,bottom-6)):
  for x in range(152,940):
   rgb=tuple(rows[y][x*bpp+k]for k in range(3))
   if max(rgb)-min(rgb)<=4 and 45<=min(rgb)<=180:ink.append((x,y,*rgb))
 if len(ink)<8:return None
 x0=min(v[0]for v in ink);y0=min(v[1]for v in ink)
 return digest([(x-x0,y-y0,r,g,b)for x,y,r,g,b in ink])

def _chunk(kind,data):return struct.pack('>I',len(data))+kind+data+struct.pack('>I',binascii.crc32(kind+data)&0xffffffff)
def annotated_png(capture):
 from wechat_ops import _png_rows
 w,h,bpp,rows=_png_rows(capture['source_small'])
 if(w,h)!=(540,1200)or bpp not in(3,4):raise ValueError('inventory_unsupported_png')
 canvas=[]
 for row in rows:
  if bpp==4 and any(v!=255 for v in row[3::4]):raise ValueError('inventory_alpha')
  rgb=row if bpp==3 else bytes(v for i,v in enumerate(row)if i%4!=3)
  canvas.append(bytearray(b'\xff\xff\xff'*GUTTER+rgb))
 def label(txt,y,color,x=3):
  y=max(0,min(h-11,int(y)-5))
  for char in txt:
   glyph=FONT[char]
   for dy,line in enumerate(glyph):
    for dx,v in enumerate(line):
     if v=='1':
      for yy in range(2):
       for xx in range(2):
        pos=(x+dx*2+xx)*3;canvas[y+dy*2+yy][pos:pos+3]=bytes(color)
   x+=len(glyph[0])*2+2
 for s in capture['slots']:
  if s.get('body_unobserved'):continue
  label(s['id'],(s['body_box'][1]+s['body_box'][3])/4,(0,50,130),30)
  if s['nickname']:label(s['nickname']['id'],(s['nickname']['box'][1]+s['nickname']['box'][3])/4,(100,20,120),2)
  if s['quote']:label(s['quote']['id'],(s['quote']['box'][1]+s['quote']['box'][3])/4,(140,60,0),58)
 for gap in capture['gaps']:label(gap['id'],(gap['box'][1]+gap['box'][3])/4,(0,100,60),30)
 raw=b''.join(b'\x00'+bytes(row)for row in canvas)
 return b'\x89PNG\r\n\x1a\n'+_chunk(b'IHDR',struct.pack('>IIBBBBB',w+GUTTER,h,8,2,0,0,0))+_chunk(b'IDAT',zlib.compress(raw))+_chunk(b'IEND',b'')

def _system_handle_exclusion(rows,bpp):
 """Fixed Android navigation handle only, below the complete chat/input UI.
 Validate its grayscale capsule instead of masking arbitrary bottom content.
 Source screenshots and their full hashes are never rewritten.
 """
 roi=[320,2360,760,2392];ink=[]
 for y in range(roi[1],roi[3]):
  xs=[]
  for x in range(roi[0],roi[2]):
   rgb=tuple(rows[y][x*bpp:x*bpp+3])
   if rgb==(247,247,247):continue
   if len(set(rgb))!=1 or not 90<=rgb[0]<247:raise ValueError('bottom_seek_system_handle_shape')
   xs.append(x);ink.append((x,y))
  if xs and xs!=list(range(xs[0],xs[-1]+1)):raise ValueError('bottom_seek_system_handle_shape')
 if not ink:raise ValueError('bottom_seek_system_handle_shape')
 box=[min(x for x,y in ink),min(y for x,y in ink),max(x for x,y in ink)+1,max(y for x,y in ink)+1]
 if(box[2]-box[0]!=428 or not(320<box[0]and box[2]<760) or not 2364<=box[1]<=2374 or box[3]-box[1]!=12
  or box[3]>2388 or {y for x,y in ink}!=set(range(box[1],box[3]))):raise ValueError('bottom_seek_system_handle_shape')
 raw=b''.join(row[roi[0]*bpp:roi[2]*bpp]for row in rows[roi[1]:roi[3]])
 return {'kind':'android_system_navigation_handle','roi':roi,'observed_capsule_box':box,
  'excluded_region_sha256':hashlib.sha256(raw).hexdigest(),'source_image_unchanged':True}

def _full_input_bottom(pixels):
 import msg_geom as g
 w,h,b,rows=pixels
 if(w,h)!=(1080,2400)or b not in(3,4):raise ValueError('inventory_full_dimensions')
 bottom=h-1
 while bottom>1200 and tuple(rows[bottom][5*b:5*b+3])!=g.BG:bottom-=1
 bottom+=1
 if not 2100<=bottom<=2250:raise ValueError('bottom_seek_unsupported_viewport')
 return bottom

def viewport(small):
 """Complete fixed chat viewport including its bottom edge, never an OCR crop."""
 from wechat_ops import _png_rows
 import msg_geom as g
 small=safe(small);full=safe(small.with_name(small.name[:-10]+'.png'))
 ss,fs=filehash(small),filehash(full);key=(str(small),str(full),ss,fs)
 if key in _VIEWPORT_CACHE:return deepcopy(_VIEWPORT_CACHE[key])
 sw,sh,sb,sr=_png_rows(str(small));w,h,b,rows=_png_rows(str(full))
 if(sw,sh,w,h)!=(540,1200,1080,2400)or b not in(3,4)or sb not in(3,4):raise ValueError('bottom_seek_dimensions')
 for channels,data in((b,rows),(sb,sr)):
  if channels==4 and any(a!=255 for row in data for a in row[3::4]):raise ValueError('bottom_seek_unsupported_alpha')
 top=g._title_bottom(sr,sb)*2;bottom=_full_input_bottom((w,h,b,rows))
 if not(220<=top<=320 and 2100<=bottom<=2250):raise ValueError('bottom_seek_unsupported_viewport')
 rgb=lambda row:row if b==3 else bytes(v for i,v in enumerate(row)if i%4!=3)
 raw=b''.join(rgb(row)for row in rows[top:bottom])
 exclusion=_system_handle_exclusion(rows,b)
 # Keep title, complete input controls, and all other bottom pixels exact.
 # Only this fixed validated system handle rectangle is excluded from equality.
 chrome=[]
 for y in list(range(96,top))+list(range(bottom,h)):
  row=rgb(rows[y])
  if 2360<=y<2392:row=row[:320*3]+row[760*3:]
  chrome.append(row)
 chrome=b''.join(chrome)
 result={'source_small':str(small),'source_full':str(full),'small_sha256':ss,'full_sha256':fs,'viewport':[0,top,w,bottom],'viewport_sha256':hashlib.sha256(raw).hexdigest(),'title_and_input_sha256':hashlib.sha256(chrome).hexdigest(),'system_handle_exclusion':exclusion}
 if len(_VIEWPORT_CACHE)>=16:_VIEWPORT_CACHE.clear()
 _VIEWPORT_CACHE[key]=deepcopy(result)
 return result

def prove_bottom_seek(captures,small):
 """Only called after existing bounded newest-direction seek has stabilized.
 Three separately saved consecutive captures imply two intervening commands;
 this proves visible end stability, not whether the device accepted each event.
 """
 if not isinstance(captures,list)or len(captures)!=3:raise ValueError('bottom_seek_three_captures_required')
 frames=[];indices=[];paths=[]
 for c in captures:
  if c.get('swipe')!=[270,950,270,200,150]or c.get('adb_returncode')!=0 or c.get('action_source')!='existing_serial_worker':raise ValueError('bottom_seek_direction_or_action_failed')
  f=viewport(c['small']);frames.append(f);paths.append(f['source_small']);indices.append(c.get('sequence'))
 if any(type(i)is not int for i in indices)or indices!=list(range(indices[0],indices[0]+3))or len(set(paths))!=3:raise ValueError('bottom_seek_consecutive_captures')
 final=viewport(small)
 root=Path(final['source_small']).parent
 if any(Path(f['source_small']).parent not in(root,root/'evidence'/'read_inventories')for f in frames):raise ValueError('bottom_seek_scope')
 if any((f['viewport'],f['viewport_sha256'],f['title_and_input_sha256'])!=(final['viewport'],final['viewport_sha256'],final['title_and_input_sha256'])for f in frames):raise ValueError('bottom_seek_not_stable_through_final')
 return {'version':'complete_viewport_bottom_seek_v2_system_handle','captures':deepcopy(captures),'frames':frames,'final':final,'commands_verified_by_caller':True,'body_or_quote_text_verified':False}

def freeze_bottom_seek(captures,small,workdir):
 """Freeze only the final three already captured ring frames; no new captures."""
 work=Path(workdir);folder=work/'evidence';folder.mkdir(mode=0o700,exist_ok=True)
 if folder.is_symlink():raise ValueError('bottom_seek_symlink_evidence')
 os.chmod(folder,0o700);folder=folder/'read_inventories';folder.mkdir(mode=0o700,exist_ok=True)
 if folder.is_symlink():raise ValueError('bottom_seek_symlink_folder')
 os.chmod(folder,0o700)
 # Check source ring files before freezing, so copying cannot repair a bad seek.
 prove_bottom_seek(captures,small)
 frozen=[];originals=[]
 for c in captures:
  source=safe(c['small']);full=safe(source.with_name(source.name[:-10]+'.png'))
  if source.parent!=work or not re.fullmatch(r'seek_bottom_slot[0-2]_small[.]png',source.name):raise ValueError('bottom_seek_ring_scope')
  base=folder/f"bottom_seek_{c['sequence']:03d}.png";mini=base.with_name(base.stem+'_small.png')
  _write(base,full.read_bytes());_write(mini,source.read_bytes());originals.extend([source,full])
  frozen.append({**c,'small':str(mini)})
 proof=prove_bottom_seek(frozen,small)
 for original in originals:original.unlink()
 return proof

def _bottom_noquote_slot(c,proof):
 if not proof:return None
 if prove_bottom_seek(proof['captures'],c['source_small'])!=proof:raise ValueError('bottom_seek_proof_invalid')
 from wechat_ops import _png_rows
 s=c['slots'][-1];g=s['geometry'];bottom=proof['final']['viewport'][3]
 if not s['quote_unknown']:return None
 if s['body_cut']or s['quote']or not(0<bottom-g['bottom']<=44):raise ValueError('bottom_seek_no_final_unknown_slot')
 w,h,b,rows=_png_rows(c['source_full'])
 if any(tuple(row[x*b:x*b+3])!=(237,237,237)for row in rows[g['bottom']:bottom]for x in range(w)):raise ValueError('bottom_seek_tail_not_blank')
 return s['id']

def unresolved_quote(item):
 return bool(item.get('quote_unknown')or QUOTE_UNKNOWN in(item.get('uncertain_parts')or[]))

def ensure_quotes_resolved(items):
 if any(unresolved_quote(m)for m in items):raise ValueError('inventory_quote_visibility_unresolved')

def build(small,screen,workdir,bottom_seek_proof=None,model_input_policy=None):
 c=detect(small,partition_centers=bool(model_input_policy));work=Path(workdir)
 if safe(small).parent!=work or work.is_symlink()or type(screen)is not int:raise ValueError('inventory_work_scope')
 if bottom_seek_proof is not None:
  if screen!=0:raise ValueError('bottom_seek_only_latest_screen')
  sid=_bottom_noquote_slot(c,bottom_seek_proof)
  c['bottom_seek_proof']=deepcopy(bottom_seek_proof);c['fully_visible_end_noquote_slot']=sid
 if model_input_policy is not None:
  if model_input_policy!='requested_parent_board_v2_native':raise ValueError('inventory_input_policy')
  c['model_input_policy']=model_input_policy
 c.update(model_image=str(safe(small)),model_image_sha256=filehash(small),model_image_dimensions=[540,1200],model_image_count=1,screen=screen)
 folder=work/'evidence';folder.mkdir(mode=0o700,exist_ok=True)
 if folder.is_symlink():raise ValueError('inventory_symlink_evidence')
 os.chmod(folder,0o700);folder=folder/'read_inventories';folder.mkdir(mode=0o700,exist_ok=True)
 if folder.is_symlink():raise ValueError('inventory_symlink_folder')
 os.chmod(folder,0o700);manifest=folder/f'screen{screen}.json';_write(manifest,json.dumps(c,ensure_ascii=False,indent=2).encode())
 return {'capture':c,'manifest_path':str(manifest),'manifest_sha256':filehash(manifest)}

def prompt(plan):
 c=plan['capture'];request=_parent_request(plan);requested=set(request['requested'])if request else None
 gaps=[g for g in c['gaps']if request is None or g['id']in request.get('requested_gaps',request['required_gaps'])]
 slots=[{k:v for k,v in x.items()if k not in('geometry','nickname_signature','nickname_component','nickname_edge_observation','component_coverage')}for x in c['slots']if requested is None or x['id']in requested]
 for x in slots:
  if x['id']==c.get('fully_visible_end_noquote_slot'):x['quote_end_visibility']='verified_complete_bottom_no_quote'
 text=(('本次只读取下方明确列出的完整父消息，不要读取其他B/N/Q；其他物理消息已另行登记为边缘义务或已读取缓存。每个列出B恰好一次。只输出下方间隙清单中列出的G，未列出G已由原图位置证据复用，不要重复输出；列出的G仍须独立逐区域读取，按其物理before顺序穿插；before对应未列出的B时也可以输出G。\n'if request else'')+'''按下方物理区域清单读取附图的微信群聊。附图为未经改动的原始540×1200截图；B/N/Q/G是清单内的技术区域编号，不是图中文字。先按每个框定位，再填写对应编号，不要靠邻近聊天内容猜归属。\nB是正文，直属N是该正文上方的昵称带，直属Q是该正文下方灰引用。只有清单中的B能输出正文，每个B恰好一次且按顺序，未列出的B不要输出；不要自行增加或删除正文。Q不是独立正文，昵称不是正文。quote_unknown=true且没有quote_end_visibility证明时，quote留空并quote_state=unknown，不能写成已确认无引用；有verified_complete_bottom_no_quote时使用none。不要输出x/y。\n只输出一个完整JSON数组。正文元素：{"type":"text|voice|image|file|other","bubble_id":"B01","nickname_id":"N01或空","name":"只抄直属N中的昵称，右侧或看不清留空","name_state":"readable|unreadable|clipped|none","text":"只抄直属B内容；图片可留空，不把引用抄进正文","quote_id":"Q01或空","quote":"只抄直属Q，保留省略号及截断","quote_state":"full|clipped|unreadable|unknown|none","uncertain":false,"uncertain_parts":[]}。\nquote_state的full只表示当前可见Q框内文字已全部读清，不表示被引用的原消息全文完整。界面原有省略号…或...必须原样保留，绝不补写省略内容；Q.cut=false且框内文字读清时仍填full。clipped仅限清单Q.cut=true；读不清填unreadable。quote_unknown的既有规则保持。\n图片/回单属于其直属N，不能使用引用作者或邻近另一气泡的昵称。@对象不是发送人。昵称证据不够时name留空、state为unreadable/clipped，不从头像或上下文猜。文字看不清保留?并标uncertain；数字、日期、否定词不得猜。\n时间/系统提示只在给定G区域中读取，元素：{"type":"time|system","gap_id":"G00","text":"原样提示文字"}，放在这个G所指定before的B之前。G无提示不输出。不要在G里输出正文或引用，也不要重写时间为推断日期。\n清单box使用原始1080×2400坐标；附图为一半尺寸540×1200，box每个数除2即可对应附图像素。Q/N/B只能归属清单中同一个B，不得借用相邻区域。\n物理正文清单：'''+json.dumps(slots,ensure_ascii=False,separators=(',',':'))+'\n间隙清单：'+json.dumps(gaps,ensure_ascii=False,separators=(',',':')))
 if request:
  text=text.replace('G无提示不输出。','每个G必须恰好输出一项，不能漏掉；即使其before正文B已缓存而未列出，也必须读这个G。清晰时间用time，系统提示用system。完全空白输出{"type":"other","gap_id":"对应G编号","gap_state":"empty","text":"","uncertain":false,"uncertain_parts":[]}；有字但看不清用gap_state=unreadable和uncertain=true，不能当空白。不得补写、猜测或改换日期、星期、时分；保留原样。')
 return text

def _identity(m):return {k:m.get(k)for k in('type','side','sender','name','text','quote')}
def _verify_actual_input(plan,obj):
 request=_parent_request(plan)
 if plan.get('capture',{}).get('model_input_policy')!=(request or{}).get('model_input_policy'):raise ValueError('inventory_input_policy_downgrade')
 if request and request.get('model_input_policy'):
  import read_input_board
  if request['model_input_policy']!=read_input_board.VERSION:raise ValueError('inventory_input_policy')
  read_input_board.verify_actual_input(plan['actual_input_binding'],plan['actual_input_diagnostic'],plan,obj)
 elif 'actual_input_binding'in plan or 'actual_input_diagnostic'in plan:raise ValueError('inventory_unbound_actual_input')

def record_response(plan,obj,stage):
 _verify_actual_input(plan,obj)
 if stage not in('normal','strict','big_budget'):raise ValueError('inventory_stage')
 p=Path(plan['manifest_path']).parent/f"screen{plan['capture']['screen']}_{stage}_response.json"
 _write(p,json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False).encode())
 return {**plan,'response_path':str(p),'response_sha256':filehash(p)}

def _binding(plan,sid,m,index):return {**({k:deepcopy(plan[k])for k in('actual_input_binding','actual_input_diagnostic')}if plan.get('actual_input_binding')else{}),**({'parent_request_path':plan['parent_request_path'],'parent_request_sha256':plan['parent_request_sha256']}if plan.get('parent_request_path')else{}),'version':VERSION,'manifest_path':plan['manifest_path'],'manifest_sha256':plan['manifest_sha256'],'slot_id':sid,'identity_sha256':digest(_identity(m)),'response_path':plan['response_path'],'response_sha256':plan['response_sha256'],'observation_index':index}

def _top_edge_kind(s):
 coverage=s.get('component_coverage',{});q=s.get('quote')
 if s.get('quote_unknown')or(q or{}).get('cut'):return None
 g=s.get('geometry',{});top=coverage.get('viewport_top');n=s.get('nickname_edge_observation')
 if coverage.get('body')=='top_cut'and s.get('body_cut')and g.get('cut')and type(top)is int and g['top']<=top+2:return 'body_top_cut'
 if(coverage.get('body')=='complete'and coverage.get('nickname')=='top_unobserved'and not s.get('body_cut')and not g.get('cut')and s.get('side')=='left'and s.get('nickname')is None and n
    and n.get('coverage')=='required_region_not_fully_observed'and n['requested_box'][1]<top==n['visible_box'][1]and n['visible_box'][3]==g['top']):return 'nickname_top_unobserved'
 return None


def _top_edge_unread(s,raw):
 """Physical parent coverage, never model labels, selects private edge routing."""
 return bool(_top_edge_kind(s)and raw.get('quote_id')==((s.get('quote')or{}).get('id','')))

def _new_group_system_notice(text,c,gap):
 """Two exact UI notice forms, only in a complete centered physical G slot.

 No sender, quantity, delivery fact or source text is inferred or rewritten.
 Ordinary chat bodies and arbitrary sentences containing 群主 remain rejected.
 """
 if not isinstance(text,str)or text!=text.strip():return False
 quoted=r'(?:"[^"\r\n]{1,80}"|“[^“”\r\n]{1,80}”)'
 enterprise=r'[^@"“”\r\n]{1,40}@[^@"“”\r\n]{1,40}'
 if not(re.fullmatch(r'(?:'+quoted+'|'+enterprise+r')已成为新群主',text)
        or re.fullmatch(enterprise+r'为企业微信用户，了解更多',text)):return False
 if c.get('gap_partition_policy')!='ordered_center_components_v1'or gap not in c.get('gaps',[]):return False
 parts=[p for p in c.get('gap_partitions',[])if gap in p.get('children',[])]
 if(len(parts)!=1 or parts[0].get('whole_parent_covered_once')is not True
    or parts[0].get('type_or_date_inferred')is not False):return False
 children=parts[0]['children'];index=gap.get('component_index')
 if(type(index)is not int or not 0<=index<len(children)or children[index]!=gap
    or gap.get('parent_gap_id')!=parts[0].get('parent_gap',{}).get('id')):return False
 try:
  component=_marker_component(c,gap)
  if not component:return False
  left,top,right,bottom=component['glyph_box']
  # Native 1080px full screenshot; a true UI center notice is centered around
  # x=540, not in a left/right body or its nickname band. Keep the 4px bound.
  return abs(left+right-1080)<=8 and bottom>top
 except (OSError,ValueError,KeyError,TypeError,IndexError,struct.error,zlib.error):return False

def _visible_nickname_unread(c,s,raw):
 """Interpret only an empty-name/none contradiction as unreadable, not absent.

 Recompute the existing physical nickname component; keep raw unchanged and
 derive unknown sender/uncertainty. A recognized name or any other state is
 never dropped, replaced, or used to infer another person's identity.
 """
 if(raw.get('name')!=''or raw.get('name_state')!='none'or s.get('side')!='left'
    or s not in c.get('slots',[])or not s.get('nickname')
    or raw.get('nickname_id')!=s['nickname'].get('id')
    or s.get('body_cut')or s.get('body_unobserved')
    or s.get('component_coverage',{}).get('nickname')!='visible_region'
    or s.get('component_coverage',{}).get('body')!='complete'):return False
 try:
  source=safe(c['source_full'])
  if filehash(source)!=c['full_sha256']:return False
  from wechat_ops import _png_rows
  index=c['slots'].index(s)
  observed=_nickname_component(_png_rows(str(source)),s['geometry'],s['nickname']['box'][1],c['slots'][:index])
  return(observed.get('complete')is True and observed==s.get('nickname_component')
    and observed.get('signature')==s.get('nickname_signature'))
 except (OSError,ValueError,KeyError,TypeError,IndexError,struct.error,zlib.error):return False

def decode(obj,plan):
 if not isinstance(obj,list):raise ValueError('inventory_array')
 response=safe(plan['response_path'])
 if filehash(response)!=plan['response_sha256']or json.loads(response.read_text())!=obj:raise ValueError('inventory_response_proof')
 _verify_actual_input(plan,obj)
 c=plan['capture'];request=_parent_request(plan);allslots=c['slots'];positions={s['id']:i for i,s in enumerate(allslots)};positions['END']=len(allslots);gap_positions={g['id']:i for i,g in enumerate(c['gaps'])};last_position=(-1,-1,-1)
 slots=[s for s in allslots if request is None or s['id']in request['requested']];ids=[s['id']for s in slots];gapmap={g['id']:g for g in c['gaps']if request is None or g['id']in request.get('requested_gaps',request['required_gaps'])};seen=[];markers=set();gap_seen=set();out=[];name_signatures={}
 for observation_index,raw in enumerate(obj):
  if not isinstance(raw,dict)or raw.get('type')not in BODY_TYPES|{'time','system'}:raise ValueError('inventory_item_type')
  if request is not None and raw.get('type')=='other'and 'gap_id'in raw:
   if set(raw)-{'type','gap_id','gap_state','text','uncertain','uncertain_parts'}:raise ValueError('inventory_gap_fields')
   gid=raw['gap_id'];gap=gapmap.get(gid)
   if gap is None or gid in gap_seen:raise ValueError('inventory_duplicate_or_unknown_gap')
   position=(positions[gap['before']],0,gap_positions[gid])
   if position<last_position:raise ValueError('inventory_marker_reordered')
   last_position=position;gap_seen.add(gid)
   if raw.get('gap_state')!='empty'or raw.get('text')!=''or raw.get('uncertain')is not False or raw.get('uncertain_parts')!=[]:raise ValueError('inventory_gap_unreadable')
   if not _gap_is_blank(c,gap):raise ValueError('inventory_gap_visible_content_cannot_be_empty')
   continue
  if raw.get('type')in('time','system'):
   if set(raw)-{'type','gap_id','text','uncertain','uncertain_parts'}:raise ValueError('inventory_marker_fields')
   gid=raw.get('gap_id');gap=gapmap.get(gid);before=ids[len(seen)]if len(seen)<len(ids)else'END'
   if not gap or (request is None and gap['before']!=before)or not isinstance(raw.get('text'),str)or not raw['text'].strip():raise ValueError('inventory_marker_slot')
   if request is not None:
    if gid in gap_seen:raise ValueError('inventory_duplicate_or_unknown_gap')
    gap_seen.add(gid)
    if type(raw.get('uncertain',False))is not bool or type(raw.get('uncertain_parts',[]))is not list or raw.get('uncertain')or raw.get('uncertain_parts')or '?'in raw['text']:raise ValueError('inventory_gap_unreadable')
    position=(positions[gap['before']],0,gap_positions[gid])
    if position<last_position:raise ValueError('inventory_marker_reordered')
    last_position=position
   if(raw['type'],gid,raw['text'])in markers:raise ValueError('inventory_duplicate_marker')
   if c.get('gap_partition_policy')=='ordered_center_components_v1':
    ui_date=r'(?:(?:(?:\d{4}年)?\d{1,2}月\d{1,2}日|今天|昨天|前天|星期[一二三四五六日天]|周[一二三四五六日天])\s*)?(?:[01]?\d|2[0-3]):[0-5]\d'
    pure_date=bool(re.fullmatch(ui_date,raw['text'].strip()))
    if raw['type']=='system'and pure_date:raise ValueError('inventory_gap_date_requires_time')
    if raw['type']=='time'and not pure_date:raise ValueError('inventory_gap_time_not_single_divider')
   if raw['type']=='time'and not re.search(r'\d{1,2}:\d{2}',raw['text']):raise ValueError('inventory_time_shape')
   if raw['type']=='system'and not(re.search(r'邀请|加入|撤回|拍了拍|以上为分享|消息|置顶|解散|移出|群聊',raw['text'])or _new_group_system_notice(raw['text'],c,gap)):raise ValueError('inventory_system_shape')
   markers.add((raw['type'],gid,raw['text']));m=deepcopy(raw);m.update(side='center',sender='',name='',quote='',cut=False,_orig=c['source_full'],_view=c['screen']);m['_inventory_raw']=deepcopy(raw);m.pop('gap_id',None);m['_physical_inventory']=_binding(plan,gid,m,observation_index);out.append(m);continue
  if set(raw)-{'type','bubble_id','nickname_id','name','name_state','text','quote_id','quote','quote_state','uncertain','uncertain_parts'}:raise ValueError('inventory_body_fields')
  bid=raw.get('bubble_id')
  if len(seen)>=len(ids)or bid!=ids[len(seen)]:raise ValueError('inventory_duplicate_missing_or_reordered_id')
  s=slots[len(seen)];seen.append(bid)
  if request is not None:
   position=(positions[bid],1,0)
   if position<last_position:raise ValueError('inventory_body_reordered')
   last_position=position
  for k in('name','text','quote'):
   if not isinstance(raw.get(k),str):raise ValueError('inventory_text_fields')
  if raw.get('nickname_id')!=((s['nickname']or{}).get('id','')):raise ValueError('inventory_nickname_owner')
  nickname_unread=_visible_nickname_unread(c,s,raw)
  ns='unreadable'if nickname_unread else raw.get('name_state');edge_kind=_top_edge_kind(s)
  if edge_kind:
   if ns not in('readable','unreadable','clipped','none'):raise ValueError('inventory_name_state_shape')
  elif not s['nickname']:
   if raw['name']or ns not in('none','clipped'):raise ValueError('inventory_nickname_invisible')
  elif ns=='readable':
   if not raw['name'].strip():raise ValueError('inventory_nickname_empty')
  elif ns not in('unreadable','clipped')or raw['name']:raise ValueError('inventory_nickname_uncertainty')
  signature=s.get('nickname_signature')
  if signature and ns=='readable':
   if signature in name_signatures and name_signatures[signature]!=raw['name']:raise ValueError('inventory_same_nickname_pixels_conflict')
   name_signatures[signature]=raw['name']
  q=s['quote'];qs=raw.get('quote_state')
  if raw.get('quote_id')!=((q or{}).get('id','')):raise ValueError('inventory_quote_owner')
  unknown=s['quote_unknown']and bid!=c.get('fully_visible_end_noquote_slot')
  edge_unread=_top_edge_unread(s,raw)
  if edge_kind=='body_top_cut':
   if qs not in('full','clipped','unreadable','unknown','none'):raise ValueError('inventory_quote_state_shape')
  elif not q:
   if raw['quote']or qs!=('unknown'if unknown else'none'):raise ValueError('inventory_phantom_or_unknown_quote')
  elif q.get('cut'):
   if qs not in('clipped','unreadable'):raise ValueError('inventory_quote_clipping')
  elif qs=='full':
   if not raw['quote'].strip():raise ValueError('inventory_missing_quote')
  elif qs!='unreadable':raise ValueError('inventory_quote_uncertainty')
  if raw['type']=='text'and not raw['text'].strip()and not s['body_cut']:raise ValueError('inventory_empty_text')
  if type(raw.get('uncertain',False))is not bool or not isinstance(raw.get('uncertain_parts',[]),list):raise ValueError('inventory_quality_shape')
  m=deepcopy(raw);m.update(side=s['side'],sender='me'if s['side']=='right'else raw['name'],cut=s['body_cut'],_orig=c['source_full'],_view=c['screen'])
  if s['side']=='left'and not m['sender']:m['sender_unknown']=True
  if nickname_unread:
   m.update(sender_unknown=True,uncertain=True,_nickname_visible_unread=True)
   m['uncertain_parts']=list(dict.fromkeys([*m.get('uncertain_parts',[]),VISIBLE_NICKNAME_UNREAD]))
  if '?'in(raw['name']+raw['text']+raw['quote'])or qs=='unreadable':m['uncertain']=True
  if q and q.get('cut'):m.update(quote_partial=True,quote_partial_observation=raw['quote'])
  if unknown:
   m.update(quote_unknown=True,quote_partial=True,quote_partial_observation='',uncertain=True)
   m['uncertain_parts']=list(dict.fromkeys([*m.get('uncertain_parts',[]),QUOTE_UNKNOWN]))
  if edge_unread:
   m.update(_top_edge_quote_unread=True,_top_edge_kind=edge_kind,uncertain=True,quote_partial=True,quote_partial_observation=raw['quote'])
   if s['side']=='left':m['sender_unknown']=True
   m['uncertain_parts']=list(dict.fromkeys([*m.get('uncertain_parts',[]),TOP_EDGE_UNREAD]))
  # Compatibility centers are generated from the physical slot, not raw OCR.
  b=s['body_box'];m['x']=(b[0]+b[2])/2/1.08;m['y']=(b[1]+b[3])/2/2.4
  m['_inventory_raw']=deepcopy(raw);m['_component_coverage']=deepcopy(s['component_coverage'])
  for technical in('bubble_id','nickname_id','quote_id','name_state','quote_state'):m.pop(technical,None)
  m['_coordinate_source']=VERSION;m['_physical_inventory']=_binding(plan,bid,m,observation_index)
  m['_geo']=deepcopy(s['geometry']);m['_geometry']={'version':c['detector_version'],'status':'partial'if s['body_cut']else'matched','mapping_kind':VERSION,'slot_id':bid,'distance':0,'body_text_verified':False,'sender_text_verified':False,'quote_text_verified':False,'coordinate_source':VERSION}
  out.append(m)
 if seen!=ids:raise ValueError('inventory_uncovered_body')
 if request is not None and gap_seen!=set(gapmap):raise ValueError('inventory_uncovered_gap')
 return out

def validate_location(item):
 try:
  b=item['_physical_inventory'];manifest=safe(b['manifest_path'])
  if b['version']!=VERSION or filehash(manifest)!=b['manifest_sha256']:return False
  c=json.loads(manifest.read_text());actual=detect(c['source_small'],partition_centers=c.get('gap_partition_policy')=='ordered_center_components_v1')
  if any(c.get(k)!=v for k,v in actual.items()):return False
  if c.get('bottom_seek_proof'):
   if c.get('screen')!=0 or _bottom_noquote_slot(c,c['bottom_seek_proof'])!=c.get('fully_visible_end_noquote_slot'):return False
  elif c.get('fully_visible_end_noquote_slot'):return False
  s=next(s for s in c['slots']if s['id']==b['slot_id']);box=s['body_box']
  if b.get('parent_request_path'):
   request=_parent_request({'capture':c,'manifest_path':str(manifest),'manifest_sha256':b['manifest_sha256'],'parent_request_path':b['parent_request_path'],'parent_request_sha256':b['parent_request_sha256']})
   if s['id']not in request['requested']or not _parent_complete_slot(c,s):return False
  response=safe(b['response_path'])
  if response.parent!=manifest.parent or filehash(response)!=b['response_sha256']:return False
  responses=json.loads(response.read_text());_verify_actual_input({**b,'capture':c},responses)
  raw=responses[b['observation_index']]
  if raw.get('bubble_id')!=s['id']or item.get('_inventory_raw')!=raw:return False
  expected={'type':raw.get('type'),'side':s['side'],'sender':'me'if s['side']=='right'else raw.get('name'),'name':raw.get('name'),'text':raw.get('text'),'quote':raw.get('quote')}
  # Location validity cannot promote an incomplete/uncertain raw observation.
  if bool(item.get('cut'))!=bool(s['body_cut']):return False
  if s['side']=='left'and not raw.get('name')and item.get('sender_unknown')is not True:return False
  nickname_unread=_visible_nickname_unread(c,s,raw)
  if bool(item.get('_nickname_visible_unread'))!=nickname_unread:return False
  if nickname_unread and(item.get('uncertain')is not True or VISIBLE_NICKNAME_UNREAD not in(item.get('uncertain_parts')or[])):return False
  required_uncertainty=bool(raw.get('uncertain'))or'?'in(raw.get('name','')+raw.get('text','')+raw.get('quote',''))or raw.get('quote_state')=='unreadable'
  if required_uncertainty and item.get('uncertain')is not True:return False
  if any(x not in(item.get('uncertain_parts')or[])for x in(raw.get('uncertain_parts')or[])):return False
  if(s.get('quote')or{}).get('cut')and(item.get('quote_partial')is not True or item.get('quote_partial_observation')!=raw.get('quote')):return False
  if s['quote_unknown']and s['id']!=c.get('fully_visible_end_noquote_slot'):
   if item.get('quote_unknown')is not True or item.get('quote_partial')is not True or item.get('uncertain')is not True or QUOTE_UNKNOWN not in(item.get('uncertain_parts')or[]):return False
  edge_unread=_top_edge_unread(s,raw)
  if item.get('_component_coverage')!=s.get('component_coverage'):return False
  if bool(item.get('_top_edge_quote_unread'))!=edge_unread:return False
  if edge_unread and(item.get('_top_edge_kind')!=_top_edge_kind(s)or s['side']=='left'and item.get('sender_unknown')is not True):return False
  if edge_unread and(item.get('uncertain')is not True or item.get('quote_partial')is not True or item.get('quote_partial_observation')!=raw['quote'] or TOP_EDGE_UNREAD not in(item.get('uncertain_parts')or[])):return False
  state=item.get('_geometry',{})
  if state.get('status')!=('partial'if s['body_cut']else'matched')or state.get('version')!=c['detector_version']or state.get('distance')!=0 or state.get('sender_text_verified')is not False or state.get('quote_text_verified')is not False:return False
  return (item.get('_orig')==c['source_full']and item.get('_geo')==s['geometry']
   and item.get('_coordinate_source')==VERSION and item.get('x')==(box[0]+box[2])/2/1.08 and item.get('y')==(box[1]+box[3])/2/2.4
   and item.get('_geometry',{}).get('mapping_kind')==VERSION and item.get('_geometry',{}).get('slot_id')==s['id']
   and item.get('_geometry',{}).get('body_text_verified')is False and digest(_identity(item))==b['identity_sha256']==digest(expected))
 except (KeyError,ValueError,TypeError,OSError,StopIteration,IndexError,struct.error,zlib.error):return False

def prepare(items,view):
 """Return visible complete items; keep edge observations separately for audit."""
 out=[];edges=[]
 for m in items:
  if m.get('type')in('time','system'):out.append(m);continue
  if not validate_location(m):raise ValueError('inventory_location_proof_invalid')
  g=m['_geo']
  if m.get('_component_coverage',{}).get('body')=='top_cut'and(g.get('quote_unknown')or(g.get('quote')or{}).get('cut')):raise ValueError('inventory_top_edge_quote_visibility_unresolved')
  if m.get('_top_edge_quote_unread'):
   edges.append(deepcopy(m));continue
  if unresolved_quote(m):
   edges.append(deepcopy(m))
   if view==0:raise ValueError('inventory_latest_quote_visibility_unknown')
  if g.get('cut'):
   edges.append(deepcopy(m))
   if g['top']<=232:continue
   if view==0:raise ValueError('inventory_latest_body_cut')
   m['_clipped_merge_only']=True
  out.append(m)
 return out,edges

def capture_overlap(older_full,newer_full):
 """A single measured capture gate, no extra swipe, screenshot or model call."""
 import screen_overlap as s
 proof=s.prove_overlap(older_full,newer_full)
 if not proof:raise ValueError('inventory_capture_pixel_overlap_unproven')
 a=detect(Path(older_full).with_name(Path(older_full).stem+'_small.png'))
 b=detect(Path(newer_full).with_name(Path(newer_full).stem+'_small.png'))
 def eligible(c,side):
  lo,hi=proof[side+'_overlap'];result=[]
  for x in c['slots']:
   if x.get('body_unobserved'):
    if not _orphan_slot_shape(x):raise ValueError('inventory_capture_invalid_orphan_parent')
    # Quote-only parents remain ordered obligations; they are never counted
    # as a complete body anchor at this pre-extraction capture gate.
    continue
   g=x['geometry'];q=g.get('quote')
   if g.get('cut')or g.get('quote_unknown')or(q or{}).get('cut'):continue
   end=max(g['bottom'],(q or{}).get('bottom',0))
   if lo<=g['top']<end<=hi and s.AREA['left']<=g['left']<g['right']<=s.AREA['right']:result.append(g)
  return result
 aa,bb=eligible(a,'older'),eligible(b,'newer');pairs=[]
 for old in aa:
  g={k:old[k]for k in('side','left','right','top','bottom')};g['top']+=proof['older_to_newer_dy'];g['bottom']+=proof['older_to_newer_dy']
  hits=[new for new in bb if s._translated_body_equal(g,{k:new[k]for k in g})]
  if len(hits)==1:pairs.append({'older_top':old['top'],'newer_top':hits[0]['top']})
 if len(pairs)<2:raise ValueError('inventory_capture_two_complete_owned_bodies_missing')
 return {'pixel_proof':proof,'complete_body_pairs':pairs,'extra_capture_attempts':0,'business_content_verified':False}


def _same_observation(a,b):
 return(a.get('_physical_inventory')==b.get('_physical_inventory')
  and _identity(a)==_identity(b)and a.get('_orig')==b.get('_orig'))


def register_top_edges(obligations,edges):
 """Persist the excluded observation, never a replacement business message."""
 for edge in edges:
  if not edge.get('_top_edge_quote_unread'):continue
  if not validate_location(edge):raise ValueError('inventory_top_edge_proof_invalid')
  key=digest(edge['_physical_inventory'])
  if any(x['obligation_id']==key for x in obligations):continue
  obligations.append({'obligation_id':key,'status':'unresolved','edge':deepcopy(edge)})


def _sender_pending_only(item):
 """A captured text body with a visible nickname that OCR did not read."""
 raw=item.get('_inventory_raw',{})
 binding=item.get('_physical_inventory',{})
 return (item.get('type')==raw.get('type')=='text' and item.get('side')=='left'
  and item.get('_nickname_visible_unread')is True and item.get('sender_unknown')is True
  and item.get('uncertain')is True and item.get('uncertain_parts')==[VISIBLE_NICKNAME_UNREAD]
  and item.get('sender')==item.get('name')==raw.get('name')==''
  and raw.get('name_state')=='none' and raw.get('uncertain')is False and raw.get('uncertain_parts')==[]
  and isinstance(raw.get('text'),str) and bool(raw['text'].strip()) and '?'not in raw['text']
  and raw.get('quote_state')=='none' and raw.get('quote_id')==raw.get('quote')==item.get('quote')==''
  and not item.get('_geo',{}).get('quote')
  and not any(item.get(k)for k in('unrecognized','date_conflict','quote_conflict','conflict_variants','numbers_corrected'))
  and all(binding.get(k)for k in('parent_request_path','actual_input_binding','actual_input_diagnostic')))


def _complete_message(item,require_quote=False,*,allow_sender_pending=False):
 import msg_geom
 if item.get('type')in('time','system')or not validate_location(item):return False
 if any(item.get(k)for k in('cut','quote_unknown','quote_partial','_clipped_merge_only','_top_edge_quote_unread')):return False
 sender_pending=allow_sender_pending and not require_quote and _sender_pending_only(item)
 if not sender_pending and any(item.get(k)for k in('uncertain','uncertain_parts','sender_unknown')):return False
 g=item['_geo'];q=g.get('quote');raw=item['_inventory_raw'];coverage=item.get('_component_coverage',{})
 if coverage.get('body')!='complete'or coverage.get('nickname')not in('visible_region','not_required'):return False
 if g['side']=='left':
  c=json.loads(safe(item['_physical_inventory']['manifest_path']).read_text());s=next(x for x in c['slots']if x['id']==item['_physical_inventory']['slot_id'])
  if not s['nickname']or not s['nickname_signature']:return False
  if not sender_pending and(raw.get('name_state')!='readable'or not raw.get('name')):return False
 if g.get('cut')or g.get('quote_unknown')and raw.get('quote_state')!='none':return False
 if not msg_geom._usable_geometry(g,item.get('type')):return False
 if q and(q.get('cut')or raw.get('quote_state')!='full'or not raw.get('quote','').strip()):return False
 return bool(q)if require_quote else True


def _top_edge_link(edge,complete):
 """Physical ownership plus strict content comparison for already-complete B/Q.
 A truly cut body is untrusted; a complete body with missing nickname is not
 allowed to change its type/text/visible quote when the sender is recovered.
 """
 import screen_overlap as overlap
 if not edge.get('_top_edge_quote_unread')or not validate_location(edge):return None
 if not _complete_message(complete):return None
 if edge['_orig']==complete['_orig']or complete.get('_view',-1)<=edge.get('_view',-1):return None
 proof=overlap.prove_overlap(complete['_orig'],edge['_orig'])
 if not proof:return None
 e=edge['_geo'];g=complete['_geo'];eq=e.get('quote');q=g.get('quote');dy=proof['older_to_newer_dy'];kind=edge.get('_top_edge_kind')
 if e['side']!=g['side']or bool(eq)!=bool(q):return None
 lo,hi=proof['newer_overlap'];area=proof['area'];end=max(e['bottom'],(eq or{}).get('bottom',0))
 if not(area['left']<=min(e['left'],(eq or e)['left'])and max(e['right'],(eq or e)['right'])<=area['right']and lo<=e['top']<end<=hi):return None
 if eq:
  if not e['bottom']<eq['top']<eq['bottom']:return None
  if any(abs(q[k]+(dy if k in('top','bottom')else 0)-eq[k])>2 for k in('left','right','top','bottom')):return None
 raw=edge['_inventory_raw'];complete_quote_observed=bool(eq and raw.get('quote_state')=='full'and raw.get('quote','').strip()and not raw.get('uncertain')and not raw.get('uncertain_parts')and '?'not in raw['quote'])
 if complete_quote_observed and edge.get('quote')!=complete.get('quote'):return None
 if kind=='body_top_cut':
  if any(abs(g[k]-e[k])>2 for k in('left','right')):return None
  if g['top']+dy>e['top']-2 or abs(g['bottom']+dy-e['bottom'])>2 or abs(e['top']-area['top'])>2:return None
 elif kind=='nickname_top_unobserved':
  shifted={k:g[k]for k in('side','left','right','top','bottom')};shifted['top']+=dy;shifted['bottom']+=dy
  if not overlap._translated_body_equal(shifted,{k:e[k]for k in shifted}):return None
  if any(edge.get(k)!=complete.get(k)for k in('type','text','quote')):return None
 else:return None
 return {'pixel_proof':proof,'complete_binding':deepcopy(complete['_physical_inventory']),
         'edge_binding':deepcopy(edge['_physical_inventory']),'incomplete_component':kind,
         'visible_body_and_quote_mapped':True,'complete_body_text_compared':kind=='nickname_top_unobserved','complete_quote_text_compared':complete_quote_observed,
         'missing_components_read_only_from_complete_older_observation':True,'sender_inferred_from_fragment':False}

def resolve_top_edges(obligations,new_items,merged):
 for obligation in obligations:
  if obligation['status']!='unresolved':continue
  edge=obligation['edge'];matches=[]
  for item in new_items:
   if not any(_same_observation(item,m)for m in merged):continue
   proof=_top_edge_link(edge,item)
   if proof:matches.append((item,proof))
  if len(matches)>1:raise ValueError('inventory_top_edge_multiple_complete_matches')
  if len(matches)==1:
   full,proof=matches[0]
   obligation.update(status='independently_read_complete',complete=deepcopy(full),proof=proof)


def finish_top_edges(obligations,collected,returned,limit):
 """Fail even at reached_top/max_screens unless each excluded edge is covered.
 The only window exception is a full requested tail whose first real message
 retains the SAME source inventory and lies wholly after the excluded edge.
 """
 report=[];real=[m for m in returned if m.get('type')not in('time','system')]
 for obligation in obligations:
  edge=obligation['edge']
  if not validate_location(edge)or digest(edge['_physical_inventory'])!=obligation['obligation_id']:raise ValueError('inventory_top_edge_proof_invalid')
  if obligation['status']=='independently_read_complete':
   full=obligation['complete'];proof=_top_edge_link(edge,full)
   if not proof or proof!=obligation['proof']or not any(_same_observation(full,m)and _complete_message(m)for m in collected):raise ValueError('inventory_top_edge_complete_observation_lost')
   report.append({'obligation_id':obligation['obligation_id'],'status':'independently_read_complete','proof':proof});continue
  if obligation['status']!='unresolved':raise ValueError('inventory_top_edge_invalid_status')
  boundary=real[0]if real else None
  eb=edge['_physical_inventory'];bb=(boundary or{}).get('_physical_inventory',{})
  same_source=all(eb.get(k)==bb.get(k)for k in('manifest_path','manifest_sha256'))and boundary and edge['_orig']==boundary.get('_orig')
  if(len(real)==limit and same_source and all(_complete_message(m)for m in real)
     and max(edge['_geo']['bottom'],(edge['_geo'].get('quote')or{}).get('bottom',0))<boundary['_geo']['top']
     and eb['observation_index']<bb['observation_index']):
   report.append({'obligation_id':obligation['obligation_id'],'status':'strictly_outside_requested_tail',
    'limit':limit,'boundary_binding':deepcopy(bb),'edge_remains_unread':True});continue
  raise ValueError('inventory_top_edge_not_independently_completed_or_outside_window')
 return {'status':'verified','obligations':report,'business_content_from_edges':False}

# Prospective, job-local reading. No failed historical response enters this state.
PARENT_POLICY='complete_parent_once_v1'

def _parent_complete_slot(c,s):
 coverage=s['component_coverage'];q=s.get('quote')
 return bool(coverage['body']=='complete'and not s['body_cut']
  and coverage['nickname']in('visible_region','not_required')
  and(s['side']=='right'or s.get('nickname')and s.get('nickname_signature')and(s.get('nickname_component')or{}).get('complete'))
  and not(q or{}).get('cut')
  and(not s['quote_unknown']or s['id']==c.get('fully_visible_end_noquote_slot')))

def _parent_request(plan):
 if not plan.get('parent_request_path'):return None
 p=safe(plan['parent_request_path']);r=json.loads(p.read_text());c=plan['capture']
 if(p.parent!=Path(plan['manifest_path']).parent or filehash(p)!=plan['parent_request_sha256']
  or r['policy']!=PARENT_POLICY or r['manifest_path']!=plan['manifest_path']
  or r['manifest_sha256']!=plan['manifest_sha256']or filehash(safe(plan['manifest_path']))!=plan['manifest_sha256']):raise ValueError('parent_request_binding')
 if r.get('model_input_policy')!=c.get('model_input_policy'):raise ValueError('parent_request_input_policy_downgrade')
 if r.get('gap_partition_policy')!=c.get('gap_partition_policy'):raise ValueError('parent_request_gap_policy_downgrade')
 if r.get('required_gaps')!=[g['id']for g in c['gaps']]:raise ValueError('parent_request_gap_coverage')
 if 'requested_gaps'in r:
  gids=r['required_gaps'];parts=[r.get(k,[])for k in('requested_gaps','reused_gaps','edge_gaps','deferred_top_gaps')]
  if any(type(x)is not list for x in parts)or sorted(sum(parts,[]))!=sorted(gids)or len(set(sum(parts,[])))!=len(gids):raise ValueError('parent_request_gap_partition')
  if any(part!=[gid for gid in gids if gid in part]for part in parts):raise ValueError('parent_request_gap_order')
  if set(r.get('bottom_name_obligations',{}))!=set(r.get('edge_gaps',[])):raise ValueError('parent_request_bottom_name_coverage')
  if set(r.get('top_gap_obligations',{}))!=set(r.get('deferred_top_gaps',[])):raise ValueError('parent_request_top_gap_coverage')
  for gid,ob in r.get('top_gap_obligations',{}).items():
   gap=next(g for g in c['gaps']if g['id']==gid)
   if _top_gap_fragment(c,gap,r['parent_ids'])!=ob:raise ValueError('parent_request_top_gap_proof_changed')
  if set(r.get('reused_gap_sources',{}))!=set(r['reused_gaps'])or set(r.get('reused_gap_proofs',{}))!=set(r['reused_gaps']):raise ValueError('parent_request_gap_bindings')
 ids=[s['id']for s in c['slots']];parts=[r[x]for x in('requested','reused','deferred')]
 if any(not isinstance(x,list)for x in parts)or sorted(sum(parts,[]))!=sorted(ids)or len(set(sum(parts,[])))!=len(ids):raise ValueError('parent_request_coverage')
 if r['requested']!=[sid for sid in ids if sid in r['requested']]:raise ValueError('parent_request_order')
 for slot in c['slots']:
  if slot['id']in r['requested']and not _parent_complete_slot(c,slot):raise ValueError('parent_request_incomplete_ocr_forbidden')
 return r

def _parent_padding_pair(oldc,newc,old,new,proof):
 """A B/Q separator can be classified differently after half-size rounding.
 Only blank separator pixels and the Q surface's existing two-pixel edge
 are eligible. No text/quote/name pixel difference is waived.
 """
 if not _parent_complete_slot(oldc,old)or not _parent_complete_slot(newc,new):return False
 oq,nq=old.get('quote'),new.get('quote');dy=proof['older_to_newer_dy']
 if not oq or not nq:return False
 ob=old['body_box'];nb=new['body_box'];o=[ob[0],ob[1]+dy,ob[2],ob[3]+dy]
 q=[oq['box'][0],oq['box'][1]+dy,oq['box'][2],oq['box'][3]+dy]
 if any(abs(o[k]-nb[k])>2 for k in(0,1,2))or any(abs(a-b)>2 for a,b in zip(q,nq['box'])):return False
 low,high=sorted((o[3],nb[3]));qt=min(q[1],nq['box'][1])
 if high>qt+2 or low>=high or low<max(o[1],nb[1]):return False
 from wechat_ops import _png_rows
 pa=_png_rows(oldc['source_full']);pb=_png_rows(newc['source_full'])
 # Except for the existing two-pixel Q rounding boundary, the changed
 # classification interval is all chat background across the complete area.
 for y in range(low,high):
  for x in range(proof['area']['left'],proof['area']['right']):
   a=pa[3][y-dy][x*pa[2]:x*pa[2]+3];b=pb[3][y][x*pb[2]:x*pb[2]+3]
   if a!=b:return False
   if y<qt-2:
    if tuple(a)!=(237,237,237):return False
   elif not(len(set(a))==1 and 219<=a[0]<=237):return False
 if not _parent_full_overlap(oldc,newc,old,new,proof):return False
 # Compare the union, including both rounded edges, not just intersection.
 top=min(_parent_extent(old)[0]+dy,_parent_extent(new)[0]);bottom=max(_parent_extent(old)[1]+dy,_parent_extent(new)[1])
 if not proof['newer_overlap'][0]<=top<bottom<=proof['newer_overlap'][1]:return False
 for y in range(top,bottom):
  for x in range(proof['area']['left'],proof['area']['right']):
   if pa[3][y-dy][x*pa[2]:x*pa[2]+3]!=pb[3][y][x*pb[2]:x*pb[2]+3]:return False
 return True

def _partial_media_complete_witness(c,slot,source,previous,parent_id):
 """Locate an unread partial media observation through a complete exact hop.
 No new image/document fact is supplied by this physical position proof.
 """
 if not previous or not parent_id or source.get('_parent_identity')!=parent_id:return None
 origin=json.loads(safe(source['_physical_inventory']['manifest_path']).read_text())
 pc=previous['plan']['capture']
 if(c['screen']!=pc['screen']+1 or len({str(Path(x['source_full']).parent)for x in(c,pc,origin)})!=1):return None
 hits=[s for s in pc['slots']if previous['ids'].get(s['id'])==parent_id]
 records=[m for m in previous['items']if m.get('_parent_identity')==parent_id]
 if len(hits)!=1 or len(records)!=1 or not _same_observation(source,records[0]):return None
 witness=hits[0]
 if not _parent_complete_slot(pc,witness):return None
 pr=_parent_request(previous['plan'])
 sid=witness['id']
 if sid in pr['reused']:
  if pr['reused_sources'].get(sid)!=source['_physical_inventory']:return None
  direct=_parent_reuse_proof(pc,witness,source)
  if not direct:return None
  expected={'mode':'origin','proof':direct,'current_to_origin_dy':direct['older_to_newer_dy']}
  if pr.get('reused_location_proofs',{}).get(sid)!=expected:return None
 elif sid in pr.get('media_refresh',{})and sid in pr['requested']:
  # A full, independently read empty-image observation is a position witness,
  # not a replacement canonical image or a new document/payment fact.
  accepted=previous.get('accepted_plan')or{}
  if any(accepted.get(k)!=previous['plan'].get(k)for k in('manifest_path','manifest_sha256','parent_request_path','parent_request_sha256')):return None
  try:
   response=safe(accepted['response_path'])
   if filehash(response)!=accepted['response_sha256']:return None
   decoded=decode(json.loads(response.read_text()),accepted)
   fresh=[m for m in decoded if m.get('_physical_inventory',{}).get('slot_id')==sid and m.get('type')not in('time','system')]
   observation=previous.get('media_observations',{}).get(sid)
   if len(fresh)!=1 or fresh[0]!=observation:return None
   _validate_media_refresh(pc,witness,observation,source,pr['media_refresh'][sid])
  except(ValueError,KeyError,TypeError,OSError):return None
  expected={'mode':'complete_fresh_empty_image_observation','media_refresh_proof':deepcopy(pr['media_refresh'][sid]),
   'observation_binding':deepcopy(observation['_physical_inventory']),
   'accepted_response_path':str(response),'accepted_response_sha256':accepted['response_sha256'],
   'canonical_source_unchanged':True,'image_content_equal':False}
 else:return None
 import screen_overlap
 proof=screen_overlap.prove_overlap(c['source_full'],pc['source_full'])
 if not proof or not _parent_pair(slot,witness,proof,c,pc):return None
 if [s['id']for s in pc['slots']if _parent_pair(slot,s,proof,c,pc)]!=[witness['id']]:return None
 return {'capture':pc,'slot':witness,'proof':proof,'receipt':{
  'mode':'adjacent_complete_exact_media_witness','parent_id':parent_id,
  'witness_manifest_path':previous['plan']['manifest_path'],
  'witness_manifest_sha256':previous['plan']['manifest_sha256'],
  'witness_request_path':previous['plan']['parent_request_path'],
  'witness_request_sha256':previous['plan']['parent_request_sha256'],
  'witness_slot':witness['id'],'witness_to_canonical':expected,
  'original_source':deepcopy(source['_physical_inventory']),
  'original_canonical_source_unchanged':True,'image_content_equal':False}}

def _canonical_media_return(c,slot,source,previous,parent_id):
 """A full media parent returns exactly to its immutable canonical pixels.
 The immediately preceding variant must itself be an accepted fresh empty
 image. No text tolerance, attachment interpretation or new OCR is supplied.
 """
 if not previous or not source or not _parent_complete_slot(c,slot)or not _complete_message(source):return None
 raw=source.get('_inventory_raw')or{}
 if (source.get('_parent_identity')!=parent_id or source.get('type')!='image'or source.get('text')!=''
     or raw.get('type')!='image'or raw.get('text')!=''
     or any(source.get(k)or raw.get(k)for k in('image_description','description','described'))):return None
 binding=source['_physical_inventory'];mp=safe(binding['manifest_path'])
 if filehash(mp)!=binding['manifest_sha256']:return None
 pc=previous['plan']['capture'];pr=_parent_request(previous['plan'])
 hits=[ss for ss in pc['slots']if previous['ids'].get(ss['id'])==parent_id]
 if len(hits)!=1:return None
 sid=hits[0]['id']
 if sid not in pr.get('media_refresh',{})or sid not in pr['requested']:return None
 canonical=_parent_reuse_proof(c,slot,source)
 if not canonical:return None
 # Reuse the existing independently checked accepted response, actual board,
 # raw quality and media refresh receipt. The canonical source stays unchanged.
 witness=_partial_media_complete_witness(c,slot,source,previous,parent_id)
 if not witness or witness['receipt']['witness_to_canonical'].get('mode')!='complete_fresh_empty_image_observation':return None
 return {'kind':'exact_canonical_media_return_v1','parent_id':parent_id,
  'current_slot':slot['id'],'current_full_sha256':c['full_sha256'],
  'canonical_source':deepcopy(binding),'canonical_pixel_proof':canonical,
  'previous_fresh_witness':witness['receipt'],'original_canonical_source_unchanged':True,
  'attachment_contents_interpreted':False,'financial_or_document_facts_verified':False}

def _exact_partial_media_witness(c,slot,source,previous,parent_id):
 """Prove every visible native pixel of a cut opaque image, including the
 input-edge tail outside the global motion ROI. It supplies no image facts.
 """
 if not previous or not source or not _complete_message(source):return None
 raw=source.get('_inventory_raw')or{}
 if(source.get('_parent_identity')!=parent_id or source.get('type')!='image'or source.get('text')!=''
    or raw.get('type')!='image'or raw.get('text')!=''
    or any(source.get(k)or raw.get(k)for k in('image_description','description','described'))):return None
 if not(slot.get('component_coverage',{}).get('body')=='bottom_cut'and slot.get('body_cut')and slot.get('geometry',{}).get('cut')):return None
 binding=source['_physical_inventory'];mp=safe(binding['manifest_path'])
 if filehash(mp)!=binding['manifest_sha256']:return None
 witness=_partial_media_complete_witness(c,slot,source,previous,parent_id)
 if not witness:
  # The complete predecessor may be the original independently accepted fresh
  # image itself. Verify its actual response/input; no earlier partial is typed.
  pc=previous['plan']['capture'];pr=_parent_request(previous['plan'])
  origin=json.loads(mp.read_text())
  if(c['screen']!=pc['screen']+1 or len({str(Path(x['source_full']).parent)for x in(c,pc,origin)})!=1):return None
  hits=[s for s in pc['slots']if previous['ids'].get(s['id'])==parent_id]
  if len(hits)!=1 or not _parent_complete_slot(pc,hits[0]):return None
  ps=hits[0];sid=ps['id'];accepted=previous.get('accepted_plan')or{}
  if(sid not in pr['requested']or sid in pr.get('media_refresh',{})
     or binding['manifest_path']!=previous['plan']['manifest_path']or binding['slot_id']!=sid
     or any(accepted.get(k)!=previous['plan'].get(k)for k in('manifest_path','manifest_sha256','parent_request_path','parent_request_sha256'))):return None
  try:
   response=safe(accepted['response_path'])
   if filehash(response)!=accepted['response_sha256']:return None
   fresh=[m for m in decode(json.loads(response.read_text()),accepted)if m.get('_physical_inventory',{}).get('slot_id')==sid and m.get('type')not in('time','system')]
   if len(fresh)!=1 or not _same_observation(source,fresh[0]):return None
  except(ValueError,KeyError,TypeError,OSError):return None
  import screen_overlap
  proof=screen_overlap.prove_overlap(c['source_full'],pc['source_full'])
  if not proof or not _parent_pair(slot,ps,proof,c,pc):return None
  if [s['id']for s in pc['slots']if _parent_pair(slot,s,proof,c,pc)]!=[sid]:return None
  witness={'capture':pc,'slot':ps,'proof':proof,'receipt':{
   'mode':'adjacent_original_fresh_empty_image_witness','parent_id':parent_id,
   'witness_manifest_path':previous['plan']['manifest_path'],'witness_manifest_sha256':previous['plan']['manifest_sha256'],
   'witness_request_path':previous['plan']['parent_request_path'],'witness_request_sha256':previous['plan']['parent_request_sha256'],
   'accepted_response_path':str(response),'accepted_response_sha256':accepted['response_sha256'],
   'witness_slot':sid,'original_source':deepcopy(binding),'original_canonical_source_unchanged':True,'image_content_equal':False}}
 pc,ps,proof=witness['capture'],witness['slot'],witness['proof'];dy=proof['older_to_newer_dy']
 if slot.get('quote')and not ps.get('quote'):return None
 if not slot.get('quote')and ps.get('quote')and ps['quote']['box'][1]-dy<c.get('viewport_bottom',2200):return None
 top=_parent_extent(slot)[0];bottom=c.get('viewport_bottom',2200)
 if not(_parent_extent(ps)[0]<=top+dy<bottom+dy<=_parent_extent(ps)[1]):return None
 from wechat_ops import _png_rows
 pa=_png_rows(c['source_full']);pb=_png_rows(pc['source_full']);left=proof['area']['left'];right=proof['area']['right']
 if not(0<=top<bottom<=pa[1]and 0<=top+dy<bottom+dy<=pb[1]and 0<=left<right<=min(pa[0],pb[0])):return None
 for y in range(top,bottom):
  for x in range(left,right):
   aa=pa[3][y][x*pa[2]:x*pa[2]+3];bb=pb[3][y+dy][x*pb[2]:x*pb[2]+3]
   if aa!=bb:return None
   if(pa[2]==4 and pa[3][y][x*pa[2]+3]!=255)or(pb[2]==4 and pb[3][y+dy][x*pb[2]+3]!=255):return None
 return {'kind':'exact_visible_partial_empty_image_v1','parent_id':parent_id,'current_slot':slot['id'],
  'current_full_sha256':c['full_sha256'],'visible_native_roi':[left,top,right,bottom],
  'previous_native_roi':[left,top+dy,right,bottom+dy],'exact_pixels':(bottom-top)*(right-left),
  'adjacent_pixel_proof':proof,'complete_predecessor':witness['receipt'],
  'original_canonical_source_unchanged':True,'image_content_equal':False,'financial_or_document_facts_verified':False}

def _opaque_media_proof(c,slot,source,previous=None,parent_id=None):
 """Same physical media position, explicitly NOT equal image content.
 A new independent empty-image observation is required in the existing call.
 """
 if not source or not _complete_message(source):return None
 raw=source.get('_inventory_raw')or{}
 if raw.get('type')!='image'or raw.get('text')!=''or source.get('text')or any(source.get(k)for k in('image_description','description','described')):return None
 partial=bool(slot.get('component_coverage',{}).get('body')=='bottom_cut'and slot.get('body_cut')and slot.get('geometry',{}).get('cut'))
 if not _parent_complete_slot(c,slot)and not partial:return None
 if partial and(slot.get('side')=='left'and not(slot.get('nickname_component')or{}).get('complete')):return None
 b=source['_physical_inventory'];mp=safe(b['manifest_path'])
 if filehash(mp)!=b['manifest_sha256']:return None
 origin=json.loads(mp.read_text());oslot=next((s for s in origin['slots']if s['id']==b['slot_id']),None)
 if not oslot or Path(c['source_full']).parent!=Path(origin['source_full']).parent:return None
 if not _parent_complete_slot(origin,oslot):return None
 import screen_overlap
 proof=screen_overlap.prove_overlap(c['source_full'],origin['source_full']);chain=None
 if not proof and partial:
  chain=_partial_media_complete_witness(c,slot,source,previous,parent_id)
  if chain:origin=chain['capture'];oslot=chain['slot'];proof=chain['proof']
 if not proof or not _parent_pair(slot,oslot,proof,c,origin):return None
 if not partial and not _parent_full_overlap(c,origin,slot,oslot,proof):return None
 if not partial and bool(slot.get('quote'))!=bool(oslot.get('quote')):return None
 if slot.get('quote')and not oslot.get('quote'):return None
 if partial and not slot.get('quote')and oslot.get('quote')and oslot['quote']['box'][1]-proof['older_to_newer_dy']<c.get('viewport_bottom',2200):return None
 from wechat_ops import _png_rows
 pa=_png_rows(c['source_full']);pb=_png_rows(origin['source_full']);dy=proof['older_to_newer_dy']
 top=min(_parent_extent(slot)[0]+dy,_parent_extent(oslot)[0]);bottom=(c.get('viewport_bottom',2200)+dy if partial else max(_parent_extent(slot)[1]+dy,_parent_extent(oslot)[1]))
 if partial:
  if not(_parent_extent(oslot)[0]<=top<bottom<=_parent_extent(oslot)[1]and proof['newer_overlap'][0]<=top<proof['newer_overlap'][1]):return None
 elif not proof['newer_overlap'][0]<=top<bottom<=proof['newer_overlap'][1]:return None
 # A partial chained observation checks the entire proven adjacent ROI plus
 # its actual visible tail. Every difference must still be in BOTH image bodies.
 if chain:top=proof['newer_overlap'][0];bottom=max(bottom,proof['newer_overlap'][1])
 ob=list(slot['body_box']);nb=oslot['body_box'];diff=[];changed_rows=set()
 if partial:ob[3]=c.get('viewport_bottom',2200)
 for y in range(top,bottom):
  for x in range(proof['area']['left'],proof['area']['right']):
   a=pa[3][y-dy][x*pa[2]:x*pa[2]+3];v=pb[3][y][x*pb[2]:x*pb[2]+3]
   if(pa[2]==4 and pa[3][y-dy][x*pa[2]+3]!=255)or(pb[2]==4 and pb[3][y][x*pb[2]+3]!=255):return None
   if a==v:continue
   if not(ob[0]<=x<ob[2]and ob[1]<=y-dy<ob[3]and nb[0]<=x<nb[2]and nb[1]<=y<nb[3]):return None
   if max(abs(a[k]-v[k])for k in range(3))>screen_overlap.MAX_PIXEL_DELTA:return None
   diff.append([x,y,list(a),list(v)]);changed_rows.add(y)
 total=(bottom-top)*(proof['area']['right']-proof['area']['left'])
 exact_partial=_exact_partial_media_witness(c,slot,source,previous,parent_id)if partial and not diff else None
 if(not diff and not exact_partial)or 1-len(diff)/total<screen_overlap.MIN_EXACT_PIXEL_RATIO or 1-len(changed_rows)/(bottom-top)<screen_overlap.MIN_EXACT_ROW_RATIO:return None
 return {'kind':'unverified_media_partial_observation'if partial else'unverified_media_observation_requires_fresh_image','partial':partial,'current_type_verified':False,'current_full_sha256':c['full_sha256'],
  'origin_binding':deepcopy(b),'physical_position_proof':proof,
  **({'complete_witness_chain':chain['receipt'],'comparison_roi':[proof['area']['left'],top,proof['area']['right'],bottom]}if chain else{}),
  **({'exact_partial_witness':exact_partial}if exact_partial else{}),'different_pixels':len(diff),'different_pixels_sha256':digest(diff),
  'image_content_equal':False,'financial_or_document_facts_verified':False,'original_canonical_source_unchanged':True}

def _validate_media_refresh(c,slot,current,source,expected):
 if _opaque_media_proof(c,slot,source)!=expected:raise ValueError('parent_media_position_proof_changed')
 if not _complete_message(current)or current.get('type')!='image'or current.get('text')!='':raise ValueError('parent_media_current_not_empty_image')
 if _identity(current)!=_identity(source):raise ValueError('parent_media_name_quote_or_content_changed')
 if any(current.get(k)for k in('image_description','description','described')):raise ValueError('parent_media_unverified_facts_forbidden')

def _parent_pair(old,new,proof,oldc=None,newc=None):
 """Unique physical identity from visible components, never from recognized text."""
 area=proof['area'];dy=proof['older_to_newer_dy'];lo,hi=proof['newer_overlap']
 if old['side']!=new['side']:return False
 def visible(box,shift):
  a,b,c,d=box;b+=shift;d+=shift
  if a<area['left']or c>area['right']:return None
  b=max(b,lo);d=min(d,hi)
  return[a,b,c,d]if d-b>=8 else None
 def eq(a,b):return a is not None and b is not None and all(abs(x-y)<=2 for x,y in zip(a,b))
 orphan=old.get('body_unobserved')or new.get('body_unobserved')
 if orphan:
  # Only the actual quoted component can link this unobserved parent. Neither
  # its quoted author/text nor the following visible reply is an owner anchor.
  if not old.get('quote')or not new.get('quote'):return False
  if any(s.get('body_unobserved')and not _orphan_slot_shape(s)for s in(old,new)):return False
  if not eq(visible(old['quote']['box'],dy),visible(new['quote']['box'],0)):return False
 elif not eq(visible(old['body_box'],dy),visible(new['body_box'],0)):
  if oldc is None or newc is None or not _parent_padding_pair(oldc,newc,old,new,proof):return False
 oq,nq=old.get('quote'),new.get('quote')
 ov=visible(oq['box'],dy)if oq else None;nv=visible(nq['box'],0)if nq else None
 if ov is not None or nv is not None:
  if not eq(ov,nv):return False
 # Complete nickname bands must have the same actual visible glyphs. Missing
 # names are not guessed, and repeated acknowledgements are not text anchors.
 if old.get('nickname')and new.get('nickname'):
  oc,nc=old.get('nickname_component')or{},new.get('nickname_component')or{}
  if not oc.get('complete')or not nc.get('complete'):return False
  if old.get('nickname_signature')!=new.get('nickname_signature')or oc['glyph_sha256']!=nc['glyph_sha256']:return False
  ob=oc['glyph_box'];nb=nc['glyph_box']
  if [ob[0],ob[1]+dy,ob[2],ob[3]+dy]!=nb:return False
  if visible(ob,dy)!=nb or visible(nb,0)!=nb:return False
 return True

def _orphan_slot_shape(s):
 q=s.get('orphan_quote_observation')or{};coverage=s.get('component_coverage')or{};box=(s.get('quote')or{}).get('box')
 return bool(s.get('body_box')is None and s.get('body_unobserved')is True and s.get('body_cut')is True
  and s.get('nickname')is None and s.get('nickname_component')is None
  and (s.get('quote')or{}).get('cut')is True and s.get('quote_unknown')is False
  and coverage.get('body')=='unobserved_quote_parent'
  and q.get('cut_top')is True and q.get('cut_bottom')is False and q.get('side')==s.get('side')
  and all(type(q.get(k))is int for k in('left','top','right','bottom'))
  and box==[q[k]for k in('left','top','right','bottom')]
  and type(coverage.get('viewport_top'))is int and coverage['viewport_top']<=q['top']<=coverage['viewport_top']+2
  and q['top']<q['bottom']and q['left']<q['right'])

def _parent_extent(s):
 boxes=[s['body_box']]if s.get('body_box')is not None else[]
 if s.get('quote'):boxes.append(s['quote']['box'])
 if s.get('nickname'):
  component=s.get('nickname_component')or{}
  boxes.append(component['glyph_box']if component.get('complete')else s['nickname']['box'])
 elif s.get('nickname_edge_observation'):boxes.append(s['nickname_edge_observation']['visible_box'])
 return min(b[1]for b in boxes),max(b[3]for b in boxes)

def _parent_full_overlap(oldc,newc,old,new,proof):
 ot,ob=_parent_extent(old);nt,nb=_parent_extent(new)
 return proof['older_overlap'][0]<=ot<ob<=proof['older_overlap'][1]and proof['newer_overlap'][0]<=nt<nb<=proof['newer_overlap'][1]

def _parent_exact_pixels(oldc,newc,old,new,proof):
 # Global motion proof permits tiny rendering noise; reuse is stricter: every
 # visible parent pixel (including all quantity/date/name/quote glyphs) is exact.
 from wechat_ops import _png_rows
 a=_png_rows(oldc['source_full']);b=_png_rows(newc['source_full']);dy=proof['older_to_newer_dy'];lo,hi=proof['newer_overlap']
 ot,ob=_parent_extent(old);nt,nb=_parent_extent(new)
 top=max(lo,ot+dy,nt);bottom=min(hi,ob+dy,nb)
 if bottom-top<8:return False
 left,right=proof['area']['left'],proof['area']['right']
 for y in range(top,bottom):
  ar=a[3][y-dy];br=b[3][y]
  if a[2]==b[2]:
   if ar[left*a[2]:right*a[2]]!=br[left*b[2]:right*b[2]]:return False
  else:
   if any(ar[x*a[2]:x*a[2]+3]!=br[x*b[2]:x*b[2]+3]for x in range(left,right)):return False
 return True

def _tiny_top_parent_resolution(c,previous,proof,matches,cache,order):
 """Resolve an unread top boundary obligation, never use it as a text anchor.
 Ordinary matching still requires >=8 visible pixels and >=2 full anchors.
 The current complete parent must receive a fresh model observation later.
 """
 if not previous or not proof or len(matches)<2 or not order:return None
 pc=previous['plan']['capture'];pr=_parent_request(previous['plan']);slots=pc['slots']
 if not slots or not pr:return None
 stub=slots[0];box=stub.get('body_box');cov=stub.get('component_coverage',{});geo=stub.get('geometry',{})
 if (not box or stub.get('body_unobserved')or stub.get('body_cut')is not True
     or cov.get('body')!='top_cut'or cov.get('nickname')!='top_unobserved'
     or stub.get('nickname')or stub.get('nickname_component')or stub.get('quote')or stub.get('quote_unknown')
     or geo.get('inventory_boundary_fragment')is not True or geo.get('geometry_supported')is not False
     or box[1]!=cov.get('viewport_top')or box[3]-box[1]<2
     or stub['id']not in pr['deferred']):return None
 pid=previous['ids'][stub['id']]
 if pid in cache or order[0]!=pid or any(j==0 for i,j in matches):return None
 if (proof.get('only_pixel_identity')is not True or proof.get('max_pixel_delta')!=0
     or proof.get('exact_pixels')!=proof.get('total_pixels')or not proof.get('total_pixels')
     or proof.get('exact_rows')!=proof.get('overlap_rows')
     or proof.get('older_path')!=c['source_full']or proof.get('newer_path')!=pc['source_full']
     or proof.get('older_sha256')!=c['full_sha256']or proof.get('newer_sha256')!=pc['full_sha256']):return None
 dy=proof['older_to_newer_dy'];lo,hi=proof['newer_overlap'];area=proof['area']
 if box[1]!=lo or not area['left']<=box[0]<box[2]<=area['right']:return None
 candidates=[]
 for i,s in enumerate(c['slots']):
  if not _parent_complete_slot(c,s)or s['side']!=stub['side']or s.get('quote')or s.get('quote_unknown'):continue
  b=s['body_box'];translated=[b[0],b[1]+dy,b[2],b[3]+dy]
  # Use the actually shared visible strip. With <=2px edge rounding,
  # an old 8/9px detector box may still expose fewer than 8 comparable px.
  if (translated[1]>=lo or not 0<min(box[3],translated[3],hi)-max(box[1],lo)<8
      or abs(translated[3]-box[3])>2 or any(abs(translated[k]-box[k])>2 for k in(0,2))
      or not area['left']<=b[0]<b[2]<=area['right']):continue
  # Existing strong identities immediately follow the tiny obligation. The
  # tiny strip never supplies either of these independent full anchors.
  anchors=[(i+1,1),(i+2,2)]
  if any(pair not in matches for pair in anchors):continue
  if any(not _parent_complete_slot(c,c['slots'][a])or not _parent_complete_slot(pc,pc['slots'][b])
      or not _parent_full_overlap(c,pc,c['slots'][a],pc['slots'][b],proof)
      or not _parent_exact_pixels(c,pc,c['slots'][a],pc['slots'][b],proof)for a,b in anchors):continue
  from wechat_ops import _png_rows
  a=_png_rows(c['source_full']);b=_png_rows(pc['source_full']);equal=True
  # All visible motion-ROI pixels, including beyond rounded body boundaries.
  for y in range(box[1],max(box[3],translated[3])):
   if any(a[3][y-dy][x*a[2]:x*a[2]+3]!=b[3][y][x*b[2]:x*b[2]+3]for x in range(area['left'],area['right'])):equal=False;break
  if equal:candidates.append((i,s,anchors,translated))
 if len(candidates)!=1:return None
 i,s,anchors,translated=candidates[0]
 return {'kind':'exact_unread_top_boundary_parent_v1','current_index':i,'current_slot_id':s['id'],
  'previous_index':0,'previous_slot_id':stub['id'],'parent_id':pid,'visible_box':deepcopy(box),
  'current_body_box':deepcopy(s['body_box']),'translated_body_box':translated,
  'full_anchor_pairs':[list(x)for x in anchors],'adjacent_pixel_proof_sha256':digest(proof),
  'current_full_sha256':c['full_sha256'],'previous_full_sha256':pc['full_sha256'],
  'previous_request_sha256':previous['plan']['parent_request_sha256'],
  'used_as_text_anchor':False,'body_text_equal':False,'previous_unread_obligation_preserved':True,
  'current_complete_parent_requires_fresh_ocr':True}

def _unread_media_candidate(c,slot,previous,witness,proof,cache):
 """Provisional physical identity only; requires a first complete observation.
 The old deferred observation has NO known type or business content.
 """
 pc=previous['plan']['capture'];pr=_parent_request(previous['plan']);sid=witness['id'];pid=previous['ids'][sid]
 if(c['screen']!=pc['screen']+1 or pid in cache or sid not in pr['deferred']
    or any(m.get('_parent_identity')==pid for m in previous['items'])
    or str(Path(c['source_full']).parent)!=str(Path(pc['source_full']).parent)
    or not _parent_complete_slot(c,slot)or not witness.get('body_box')or witness.get('body_unobserved')
    or not _parent_pair(slot,witness,proof,c,pc)):return None
 if [s['id']for s in pc['slots']if _parent_pair(slot,s,proof,c,pc)]!=[sid]:return None
 # At least two OTHER complete independently read parents establish motion.
 anchors=[]
 for i,s in enumerate(c['slots']):
  if s['id']==slot['id']or not _parent_complete_slot(c,s):continue
  hits=[(j,n)for j,n in enumerate(pc['slots'])if n['id']!=sid and _parent_complete_slot(pc,n)and _parent_pair(s,n,proof,c,pc)]
  if len(hits)>1:return None
  if not hits:continue
  j,n=hits[0]
  if previous['ids'][n['id']]not in cache:continue
  if _parent_full_overlap(c,pc,s,n,proof)and _parent_exact_pixels(c,pc,s,n,proof):anchors.append((i,j))
 if len(anchors)<2 or len({j for i,j in anchors})!=len(anchors)or anchors!=sorted(anchors,key=lambda x:x[1]):return None
 from wechat_ops import _png_rows
 import screen_overlap
 a=_png_rows(c['source_full']);b=_png_rows(pc['source_full']);dy=proof['older_to_newer_dy'];top,bottom=proof['newer_overlap'];left,right=proof['area']['left'],proof['area']['right'];ob=slot['body_box'];nb=witness['body_box'];diff=[];changed_rows=set()
 for y in range(top,bottom):
  ar=a[3][y-dy];br=b[3][y]
  for x in range(left,right):
   av=ar[x*a[2]:x*a[2]+3];bv=br[x*b[2]:x*b[2]+3]
   if(a[2]==4 and ar[x*a[2]+3]!=255)or(b[2]==4 and br[x*b[2]+3]!=255):return None
   if av==bv:continue
   if not(ob[0]<=x<ob[2]and ob[1]<=y-dy<ob[3]and nb[0]<=x<nb[2]and nb[1]<=y<nb[3]):return None
   if max(abs(av[k]-bv[k])for k in range(3))>screen_overlap.MAX_PIXEL_DELTA:return None
   diff.append([x,y,list(av),list(bv)]);changed_rows.add(y)
 total=(bottom-top)*(right-left)
 if not diff or 1-len(diff)/total<screen_overlap.MIN_EXACT_PIXEL_RATIO or 1-len(changed_rows)/(bottom-top)<screen_overlap.MIN_EXACT_ROW_RATIO:return None
 return {'kind':'unread_parent_pending_first_complete_observation','parent_id':pid,
  'previous_manifest_path':previous['plan']['manifest_path'],'previous_manifest_sha256':previous['plan']['manifest_sha256'],
  'previous_request_path':previous['plan']['parent_request_path'],'previous_request_sha256':previous['plan']['parent_request_sha256'],
  'previous_slot':sid,'current_slot':slot['id'],'physical_position_proof':proof,
  'other_complete_anchor_pairs':[list(x)for x in anchors],'different_pixels':len(diff),'different_pixels_sha256':digest(diff),
  'previous_type_verified':False,'previous_business_content_verified':False,'current_type_verified':False,
  'requires_fresh_complete_observation':True,'allowed_fresh_types':['image','text'],'first_observation_only':True,
  'pixel_differences':diff,'pixel_difference_y_frame':'previous','business_content_equal':False,
  'image_content_equal':False,'financial_or_document_facts_verified':False}


def _validate_unread_media_fresh(item):
 raw=item.get('_inventory_raw')or{}
 if(not _complete_message(item)or item.get('type')!='image'or item.get('text')!=''
    or raw.get('type')!='image'or raw.get('text')!=''
    or any(item.get(k)or raw.get(k)for k in('image_description','description','described'))):raise ValueError('parent_unread_media_fresh_not_empty_image')


def _validate_unread_parent_fresh(item,provisional):
 """First full text is a new canonical observation, never a tolerated rewrite
 of previously accepted text. Keep the original empty-image validator intact.
 """
 if(provisional.get('kind')!='unread_parent_pending_first_complete_observation'
    or provisional.get('first_observation_only')is not True
    or provisional.get('previous_type_verified')is not False
    or provisional.get('previous_business_content_verified')is not False
    or provisional.get('requires_fresh_complete_observation')is not True
    or provisional.get('allowed_fresh_types')!=['image','text']):raise ValueError('parent_unread_first_observation_contract')
 if item.get('type')=='image':
  _validate_unread_media_fresh(item);return
 raw=item.get('_inventory_raw')or{}
 if(not _complete_message(item)or item.get('type')!='text'or raw.get('type')!='text'
    or not isinstance(item.get('text'),str)or not item['text'].strip()or raw.get('text')!=item['text']
    or any(item.get(k)or raw.get(k)for k in('image_description','description','described'))):raise ValueError('parent_unread_fresh_text_not_complete')
 # No normalization, emoji removal, date/quantity coercion, or quality clearing.
 # The complete original raw/input binding is retained and later checks remain.


def _tiny_bottom_parent_resolution(c,previous,proof,matches,cache):
 """Locate a previously complete parent's tiny bottom cap from exact pixels.
 It remains a partial observation; the immutable original supplies all fields.
 No text/width equivalence or missing quote/name inference is introduced.
 """
 if not previous or not proof or len(matches)<2 or not c['slots']:return None
 if len({i for i,j in matches})!=len(matches)or len({j for i,j in matches})!=len(matches)or matches!=sorted(matches)or matches!=sorted(matches,key=lambda x:x[1]):return None
 pc=previous['plan']['capture'];pr=_parent_request(previous['plan']);slot=c['slots'][-1]
 box=slot.get('body_box');co=slot.get('component_coverage',{});geo=slot.get('geometry',{});nc=slot.get('nickname_component')or{}
 if(c['screen']!=pc['screen']+1 or Path(c['source_full']).parent!=Path(pc['source_full']).parent
    or not box or slot.get('body_unobserved')or slot.get('body_cut')is not True
    or co.get('body')!='bottom_cut'or slot.get('side')!='left'or not nc.get('complete')
    or not slot.get('nickname')or slot.get('nickname_edge_observation')or slot.get('quote')
    or geo.get('inventory_boundary_fragment')is not True or geo.get('geometry_supported')is not False
    or len(c['slots'])-1 in {i for i,j in matches}):return None
 dy=proof['older_to_newer_dy'];lo,hi=proof['newer_overlap'];bottom=c['viewport_bottom']
 visible=min(box[3]+dy,hi)-max(box[1]+dy,lo)
 if not 0<visible<8 or not box[1]<box[3]<=bottom:return None
 anchors=[]
 for i,j in matches:
  a,b=c['slots'][i],pc['slots'][j];pid=previous['ids'][b['id']]
  if(pid in cache and _parent_complete_slot(c,a)and _parent_complete_slot(pc,b)
     and _parent_full_overlap(c,pc,a,b,proof)and _parent_exact_pixels(c,pc,a,b,proof)):
   anchors.append([i,j])
 if len(anchors)<2:return None
 from wechat_ops import _png_rows
 pa=_png_rows(c['source_full']);pb=_png_rows(pc['source_full']);left,right=proof['area']['left'],proof['area']['right'];candidates=[]
 for j,n in enumerate(pc['slots']):
  pid=previous['ids'][n['id']];source=cache.get(pid);nn=n.get('nickname_component')or{}
  if(j in {jj for ii,jj in matches}or j<=max(jj for ii,jj in matches)or not source
     or source.get('_parent_identity')!=pid or not _complete_message(source)or not _parent_complete_slot(pc,n)
     or n.get('side')!='left'or not nn.get('complete')or not n.get('nickname')
     or slot.get('nickname_signature')!=n.get('nickname_signature')or nc['glyph_sha256']!=nn['glyph_sha256']
     or[nc['glyph_box'][0],nc['glyph_box'][1]+dy,nc['glyph_box'][2],nc['glyph_box'][3]+dy]!=nn['glyph_box']
     or box[1]+dy!=n['body_box'][1]or bottom+dy>=n['body_box'][3]):continue
  prior=[m for m in previous['items']if m.get('_parent_identity')==pid]
  if len(prior)!=1 or prior[0]!=source:continue
  if n['id']in pr['reused']:
   if pr['reused_sources'].get(n['id'])!=source['_physical_inventory']:continue
  elif n['id']in pr['requested']:
   if source['_physical_inventory'].get('manifest_path')!=previous['plan']['manifest_path']or source['_physical_inventory'].get('slot_id')!=n['id']:continue
  else:continue
  binding=source['_physical_inventory'];mp=safe(binding['manifest_path'])
  if filehash(mp)!=binding['manifest_sha256']:continue
  origin=json.loads(mp.read_text());origins=[x for x in origin['slots']if x['id']==binding['slot_id']]
  if len(origins)!=1 or Path(origin['source_full']).parent!=Path(c['source_full']).parent:continue
  oslot=origins[0];on=oslot.get('nickname_component')or{}
  if not _parent_complete_slot(origin,oslot)or not on.get('complete')or on['glyph_sha256']!=nc['glyph_sha256']:continue
  od=on['glyph_box'][1]-nc['glyph_box'][1]
  if[nc['glyph_box'][0],nc['glyph_box'][1]+od,nc['glyph_box'][2],nc['glyph_box'][3]+od]!=on['glyph_box']:continue
  # Original half-size detection has the same two-native-pixel geometry bound
  # as _parent_pair. All actual nickname/body pixels below must still be exact.
  if abs(box[1]+od-oslot['body_box'][1])>2 or bottom+od>=oslot['body_box'][3]:continue
  top=slot['nickname']['box'][1];po=_png_rows(origin['source_full'])
  if not(0<=top<bottom<=pa[1]and 0<=top+dy<bottom+dy<=pb[1]and 0<=top+od<bottom+od<=po[1]):continue
  exact=True
  for y in range(top,bottom):
   for x in range(left,right):
    values=[p[3][yy][x*p[2]:x*p[2]+3]for p,yy in((pa,y),(pb,y+dy),(po,y+od))]
    if values[0]!=values[1]or values[0]!=values[2]or any(p[2]==4 and p[3][yy][x*p[2]+3]!=255 for p,yy in((pa,y),(pb,y+dy),(po,y+od))):exact=False;break
   if not exact:break
  if not exact:continue
  candidates.append({'kind':'exact_bottom_tiny_known_parent_v1','parent_id':pid,'current_slot_id':slot['id'],
   'current_index':len(c['slots'])-1,'previous_slot_id':n['id'],'previous_index':j,
   'current_full_sha256':c['full_sha256'],'visible_native_roi':[left,top,right,bottom],
   'previous_native_roi':[left,top+dy,right,bottom+dy],'origin_native_roi':[left,top+od,right,bottom+od],
   'exact_pixels':(bottom-top)*(right-left),'actual_input_edge_checked':True,'other_complete_anchor_pairs':anchors,
   'previous_manifest_path':previous['plan']['manifest_path'],'previous_manifest_sha256':previous['plan']['manifest_sha256'],
   'previous_request_path':previous['plan']['parent_request_path'],'previous_request_sha256':previous['plan']['parent_request_sha256'],
   'canonical_source':deepcopy(binding),'original_canonical_source_unchanged':True,
   'current_business_content_inferred':False,'current_quote_state_inferred':False,'current_remains_partial':True})
 return candidates[0]if len(candidates)==1 else None

class ParentReadState:
 """One ordered read, complete original records + deferred physical parents.
 The source response remains immutable. Reused records retain their original
 frame/slot/response binding; a separate capture plan records the mapping.
 """
 def __init__(self,workdir,conversation):
  if conversation not in _pilot_conversations():raise ValueError('parent_read_scope')
  self.work=str(Path(workdir).resolve());self.frames=[];self.cache={};self.order=[];self.pending=None;self.observations={};self.capture_intervals={}
 def plan(self,plan):
  if self.pending is not None:raise ValueError('parent_previous_frame_uncommitted')
  c=plan['capture']
  if str(Path(c['source_full']).parent)!=self.work or c['screen']!=len(self.frames):raise ValueError('parent_job_or_sequence')
  proof=None;mapping={};matches=[];tiny=None;bottom_tiny=None;bottom_quote=None;unread_media={};canonical_returns={}
  if self.frames:
   previous=self.frames[-1];pc=previous['plan']['capture']
   import screen_overlap
   proof=screen_overlap.prove_overlap(c['source_full'],pc['source_full'])
   if not proof:raise ValueError('parent_adjacent_pixels_not_proven')
   for i,s in enumerate(c['slots']):
    candidates=[(j,n)for j,n in enumerate(pc['slots'])if _parent_pair(s,n,proof,c,pc)]
    if len(candidates)>1:raise ValueError('parent_multiple_physical_matches')
    if candidates:
     j,n=candidates[0]
     if not _parent_exact_pixels(c,pc,s,n,proof):
      returned=_canonical_media_return(c,s,self.cache.get(previous['ids'][n['id']]),previous,previous['ids'][n['id']])
      if returned:canonical_returns[s['id']]=returned
      elif not _opaque_media_proof(c,s,self.cache.get(previous['ids'][n['id']]),previous,previous['ids'][n['id']]):
       provisional=_unread_media_candidate(c,s,previous,n,proof,self.cache)
       if not provisional:raise ValueError('parent_visible_component_pixels_changed')
       unread_media[s['id']]=provisional
     if _parent_complete_slot(c,s)and _parent_complete_slot(pc,n)and not _parent_full_overlap(c,pc,s,n,proof):raise ValueError('parent_complete_pixels_not_fully_covered')
     matches.append((i,j));mapping[s['id']]=previous['ids'][n['id']]
   if len(matches)<2 or len({j for i,j in matches})!=len(matches)or matches!=sorted(matches,key=lambda x:x[1]):raise ValueError('parent_overlap_not_unique_ordered')
   tiny=_tiny_top_parent_resolution(c,previous,proof,matches,self.cache,self.order)
   if tiny:
    matches=[(tiny['current_index'],0),*matches];mapping[tiny['current_slot_id']]=tiny['parent_id']
   bottom_tiny=_tiny_bottom_parent_resolution(c,previous,proof,matches,self.cache)
   if bottom_tiny:
    matches.append((bottom_tiny['current_index'],bottom_tiny['previous_index']));mapping[bottom_tiny['current_slot_id']]=bottom_tiny['parent_id']
   bottom_quote=_bottom_quote_parent_resolution(c,previous,proof,matches,self.cache)
   if bottom_quote:
    matches.append((bottom_quote['current_index'],bottom_quote['previous_index']));mapping[bottom_quote['current_slot_id']]=bottom_quote['parent_id']
  ids={s['id']:mapping.get(s['id'],digest({'job':self.work,'manifest':plan['manifest_sha256'],'slot':s['id']}))for s in c['slots']}
  sequence=[ids[s['id']]for s in c['slots']]
  if len(set(sequence))!=len(sequence):raise ValueError('parent_same_physical_id_twice')
  if self.order:
   ks=[k for k in range(1,min(len(sequence),len(self.order))+1)if sequence[-k:]==self.order[:k]]
   if len(ks)!=1:raise ValueError('parent_physical_window_gap')
   neworder=sequence[:-ks[0]]+self.order
  else:neworder=sequence
  requested=[];reused=[];deferred=[];location_proofs={};media_refresh={}
  for s in c['slots']:
   pid=ids[s['id']]
   if pid in self.cache:
    if not _complete_message(self.cache[pid],allow_sender_pending=True):raise ValueError('parent_cache_source_not_complete')
    location=({'mode':'exact_bottom_tiny_observation','proof':bottom_tiny}if bottom_tiny and s['id']==bottom_tiny['current_slot_id']else {'mode':'exact_bottom_quote_observation','proof':bottom_quote,'current_to_origin_dy':bottom_quote['current_to_origin_dy']}if bottom_quote and s['id']==bottom_quote['current_slot_id']else _parent_reuse_location(c,s,self.cache[pid],self.frames[-1]if self.frames else None,pid))
    if not location:
     media=_opaque_media_proof(c,s,self.cache[pid],self.frames[-1]if self.frames else None,pid)
     if not media:raise ValueError('parent_reused_components_not_covered')
     if media['partial']:
      reused.append(s['id']);location_proofs[s['id']]={'mode':'unverified_media_partial','proof':media};continue
     requested.append(s['id']);media_refresh[s['id']]=media;continue
    location_proofs[s['id']]=location
    reused.append(s['id'])
   elif _parent_complete_slot(c,s):requested.append(s['id'])
   else:deferred.append(s['id'])
  gap_request=_marker_reuse_plan(c,self.frames[-1]if self.frames else None,proof,ids)
  r={'policy':PARENT_POLICY,**({'gap_partition_policy':c['gap_partition_policy']}if c.get('gap_partition_policy')else{}),**({'model_input_policy':c['model_input_policy']}if c.get('model_input_policy')else{}),'job_root':self.work,'screen':c['screen'],**gap_request,
   'manifest_path':plan['manifest_path'],'manifest_sha256':plan['manifest_sha256'],
   'requested':requested,'reused':reused,'deferred':deferred,'media_refresh':media_refresh,'required_gaps':[g['id']for g in c['gaps']],'parent_ids':ids,
   'adjacent_pixel_proof':proof,'ordered_slot_pairs':matches,'tiny_top_parent_resolution':tiny,'unread_media_candidates':unread_media,
   **({'tiny_bottom_parent_resolution':bottom_tiny}if bottom_tiny else{}),
   **({'bottom_quote_parent_resolution':bottom_quote}if bottom_quote else{}),
   **({'canonical_media_returns':canonical_returns}if canonical_returns else{}),
   'reused_sources':{sid:deepcopy(self.cache[ids[sid]]['_physical_inventory'])for sid in reused},
   'reused_location_proofs':location_proofs,
   'coverage_complete':True,'body_text_verified_by_geometry':False}
  p=Path(plan['manifest_path']).parent/f"screen{c['screen']}_parent_request.json";_write(p,json.dumps(r,ensure_ascii=False,indent=2).encode())
  result={**plan,'parent_request_path':str(p),'parent_request_sha256':filehash(p)}
  self.pending={'plan':result,'request':r,'ids':ids,'neworder':neworder}
  return result
 def accept(self,plan,messages):
  p=self.pending
  if not p or plan.get('parent_request_sha256')!=p['plan']['parent_request_sha256']:raise ValueError('parent_request_not_current')
  r=_parent_request(plan);c=plan['capture'];fresh={};markers={}
  gap_expected=_marker_reuse_plan(c,self.frames[-1]if self.frames else None,r['adjacent_pixel_proof'],p['ids'])
  if any(r.get(k)!=v for k,v in gap_expected.items()):raise ValueError('parent_gap_reuse_changed')
  for gid,binding in r['reused_gap_sources'].items():
   witness=r['reused_gap_proofs'][gid]['previous_gap_id'];source=self.frames[-1]['gap_items'][witness]
   if source['_physical_inventory']!=binding:raise ValueError('parent_gap_origin_changed')
   markers[gid]=[deepcopy(source)]
  for m in messages:
   b=m['_physical_inventory'];sid=b['slot_id']
   if m['type']in('time','system'):
    raw=m['_inventory_raw'];path=safe(b['response_path'])
    if(filehash(path)!=b['response_sha256']or json.loads(path.read_text())[b['observation_index']]!=raw
     or digest(_identity(m))!=b['identity_sha256']):raise ValueError('parent_marker_source_changed')
    if sid not in r['requested_gaps']or sid in markers:raise ValueError('parent_gap_unrequested_response')
    markers[sid]=[deepcopy(m)];continue
   if sid not in r['requested']or sid in fresh or not _complete_message(m,allow_sender_pending=True):raise ValueError('parent_fresh_message_not_complete')
   fresh[sid]=deepcopy(m)
  if set(fresh)!=set(r['requested']):raise ValueError('parent_fresh_coverage')
  for sid,m in fresh.items():
   pid=p['ids'][sid]
   if pid in self.cache:
    if sid not in r.get('media_refresh',{}):raise ValueError('parent_independent_ocr_for_cached_source_forbidden')
    _validate_media_refresh(c,next(s for s in c['slots']if s['id']==sid),m,self.cache[pid],r['media_refresh'][sid])
   elif sid in r.get('media_refresh',{}):raise ValueError('parent_media_refresh_without_origin')
  for sid in r.get('unread_media_candidates',{}):
   if sid not in fresh:raise ValueError('parent_unread_media_fresh_missing')
   _validate_unread_parent_fresh(fresh[sid],r['unread_media_candidates'][sid])
  top_resolved=_validate_top_gap_markers(r.get('top_gap_resolutions',{}),markers,r['requested_gaps'])
  _parent_names(c,p['ids'],self.cache,fresh)
  # Commit only after the complete response has passed all existing semantics.
  for sid,m in fresh.items():
   pid=p['ids'][sid]
   if sid not in r.get('media_refresh',{}):m['_parent_identity']=pid;self.cache[pid]=m
  gap_items={gid:deepcopy(items[0])for gid,items in markers.items()}
  out=[]
  for s in c['slots']:
   sid=s['id'];pid=p['ids'][sid]
   for gap in c['gaps']:
    if gap['before']==sid:out.extend(markers.pop(gap['id'],[]))
   self.observations.setdefault(pid,[]).append({'manifest_path':plan['manifest_path'],'manifest_sha256':plan['manifest_sha256'],'slot_id':sid,'screen':c['screen'],'deferred_before_model':sid in r['deferred']})
   if pid in self.cache:out.append(deepcopy(self.cache[pid]))
  for gap in c['gaps']:
   if gap['before']=='END':out.extend(markers.pop(gap['id'],[]))
  if markers:raise ValueError('parent_marker_not_placed')
  frame={'plan':p['plan'],'accepted_plan':deepcopy(plan),'ids':p['ids'],'items':deepcopy(out),'gap_items':gap_items,'bottom_name_obligations':deepcopy(r.get('bottom_name_obligations',{})),'top_gap_obligations':deepcopy(r.get('top_gap_obligations',{})),'top_gap_resolutions':top_resolved,'media_observations':{sid:deepcopy(fresh[sid])for sid in r.get('media_refresh',{})}};self.frames.append(frame);self.order=p['neworder'];self.pending=None
  _write(Path(plan['manifest_path']).parent/f"screen{c['screen']}_parent_assembly.json",json.dumps({'policy':PARENT_POLICY,'request_sha256':plan['parent_request_sha256'],'items':out,'gap_items':gap_items,'bottom_name_obligations':deepcopy(r.get('bottom_name_obligations',{})),'top_gap_obligations':deepcopy(r.get('top_gap_obligations',{})),'top_gap_resolutions':top_resolved,'media_observations':{sid:deepcopy(fresh[sid])for sid in r.get('media_refresh',{})},'deferred_parent_ids':[p['ids'][sid]for sid in r['deferred']]},ensure_ascii=False,indent=2).encode())
  return out
 def prepared(self,messages,view):
  if not self.frames or view!=len(self.frames)-1:raise ValueError('parent_prepare_sequence')
  expected=self.frames[-1]['items']
  if messages!=expected:raise ValueError('parent_prepared_source_changed')
  for m in messages:
   if m['type']not in('time','system')and not _complete_message(m,allow_sender_pending=True):raise ValueError('parent_prepared_not_complete')
  return messages
 def merge(self,older,newer,sig):
  def key(m):
   if m['type']in('time','system'):return('marker',sig(m),_parent_marker_quality(m))
   kind='sender_pending'if _sender_pending_only(m)else'parent'
   return(kind,m['_parent_identity'],sig(m))
  a,b=list(map(key,older)),list(map(key,newer))
  if not a:return newer
  if not b:return older
  ks=[k for k in range(1,min(len(a),len(b))+1)if a[-k:]==b[:k]and any(x[0]=='parent'for x in a[-k:])]
  if not ks:raise ValueError('parent_complete_message_or_time_window_gap')
  k=max(ks);result=older[:-k]+newer
  ids=[m['_parent_identity']for m in result if m['type']not in('time','system')]
  if len(set(ids))!=len(ids)or ids!=[pid for pid in self.order if pid in set(ids)]:raise ValueError('parent_merged_order_or_duplicate')
  return result
 def needs_more_time_context(self):
  pending={}
  for frame in self.frames:
   for ob in frame.get('top_gap_obligations',{}).values():pending[digest(ob)]=ob
   for resolution in frame.get('top_gap_resolutions',{}).values():
    key=digest(resolution['obligation'])
    if key not in pending:raise ValueError('parent_top_gap_resolution_without_obligation')
    pending.pop(key)
  return bool(pending)
 def _check_top_gap_sequence(self,collected,returned):
  for frame in self.frames:
   for resolution in frame.get('top_gap_resolutions',{}).values():
    binding=resolution['complete_marker_source'];pid=resolution['obligation']['following_parent_id']
    markers=[i for i,m in enumerate(collected)if m.get('type')in('time','system')and m.get('_physical_inventory')==binding]
    bodies=[i for i,m in enumerate(collected)if m.get('_parent_identity')==pid]
    expected_bindings=[binding,*resolution.get('following_marker_sources',[])]
    if len(markers)!=1 or len(bodies)!=1 or markers[0]+len(expected_bindings)!=bodies[0]:raise ValueError('parent_top_gap_resolved_marker_not_before_parent')
    chain=collected[markers[0]:bodies[0]]
    if [m.get('_physical_inventory')for m in chain]!=expected_bindings or any(m.get('type')not in('time','system')or not _parent_marker_valid(m)for m in chain):raise ValueError('parent_top_gap_final_marker_changed')
    times=[m['text']for m in chain if m['type']=='time']
    for m in returned:
     if m.get('_parent_identity')==pid and times and '_section'in m and m['_section']!=times[-1]:raise ValueError('parent_top_gap_final_time_section_changed')
  return True
 def record_capture(self,small,started,finished):
  # Actual screenshot call interval; never infer an old capture time from mtime.
  if not all(type(v)in(int,float)for v in(started,finished))or not(0<started<=finished and finished-started<=120):raise ValueError('live_window_capture_interval')
  p=safe(small);full=safe(p.with_name(p.name[:-10]+'.png'))
  if p.parent!=Path(self.work)or str(p)in self.capture_intervals:raise ValueError('live_window_capture_scope')
  interval={'started_epoch':started,'finished_epoch':finished,'small_sha256':filehash(p),'full_sha256':filehash(full)}
  # Keep the actual call interval even when no optional date anchor is emitted.
  # The original PNG bytes and caller-supplied clock bounds are never inferred.
  folder=Path(self.work)/'evidence'
  for directory in (folder,folder/'read_capture_intervals'):
   if directory.is_symlink():raise ValueError('capture_interval_unsafe_directory')
   directory.mkdir(mode=0o700,exist_ok=True);os.chmod(directory,0o700)
  target=folder/'read_capture_intervals'/(p.stem+'.json')
  receipt={'schema_version':1,'kind':'actual_screenshot_call_interval_v1',
   'job_id':Path(self.work).name,'source_small':str(p),'source_full':str(full),
   'capture_interval':interval,'time_source':'caller_screenshot_start_and_return'}
  _write(target,(json.dumps(receipt,ensure_ascii=False,sort_keys=True,indent=2)+'\n').encode())
  if json.loads(safe(target).read_text())!=receipt:raise ValueError('capture_interval_readback_changed')
  self.capture_intervals[str(p)]=interval


 def live_window(self,collected,limit,*,audit=True):
  """Prove the complete current suffix, never a regex-only early stop.
  All retained body/marker observations and their physical order are replayed.
  Unread older history stays recorded and may only precede the first retained
  complete shared parent. This proof does not waive downstream source review.
  """
  if limit!=40 or self.pending is not None or not self.frames:return None
  # This optional early stop certifies only an entirely identified suffix.
  # A sender-pending observation follows the ordinary full-window proof.
  if any(_sender_pending_only(m)for m in collected):return None
  ends=[(i,re.fullmatch(r'[\s—-]*以上为分享的([1-9][0-9]*)条聊天记录[\s—-]*',m.get('text','')))for i,m in enumerate(collected)if m.get('type')=='system']
  ends=[(i,m)for i,m in ends if m]
  invites=[i for i,m in enumerate(collected)if m.get('type')=='system'and re.fullmatch(r'.+邀请你加入了群聊，并分享了聊天记录(?: 群聊参与人还有：.+)?',re.sub(r'\s+',' ',m.get('text','')))]
  if len(ends)!=1 or len(invites)!=1:return None
  end,match=ends[0];invite=invites[0]
  if not(end<invite)or any(m.get('type')!='time'for m in collected[end+1:invite]):return None
  body=lambda m:m.get('type')not in('time','system')
  shared=[m for m in collected[:end]if body(m)];live=[m for m in collected[invite+1:]if body(m)]
  if not shared or not live or len(shared)+len(live)>limit:return None
  if any(m.get('type')=='system'for m in collected[:end]+collected[invite+1:]):return None
  first=next(i for i,m in enumerate(collected[invite+1:],invite+1)if body(m))
  live_times=[m for m in collected[invite+1:first]if m.get('type')=='time']
  # A shared-segment date cannot stand in for the first actual live date.
  if not live_times or not re.fullmatch(r'(?:(?:\d{4}年)?\d{1,2}月\d{1,2}日)\s+\d{1,2}:\d{2}',live_times[-1].get('text','')):return None
  ids=[m.get('_parent_identity')for m in collected if body(m)]
  if len(set(ids))!=len(ids)or ids!=[pid for pid in self.order if pid in self.cache]:raise ValueError('live_window_complete_parents_changed')
  for m in collected:
   if body(m):
    original=self.cache.get(m.get('_parent_identity'),{})
    binding=m['_physical_inventory'];response=safe(binding['response_path'])
    if filehash(response)!=binding['response_sha256']or json.loads(response.read_text())[binding['observation_index']]!=m.get('_inventory_raw')or digest(_identity(m))!=binding['identity_sha256']:raise ValueError('live_window_parent_raw_changed')
    if(any(m.get(k)for k in('cut','uncertain','uncertain_parts','sender_unknown','quote_unknown','quote_partial','_clipped_merge_only','_top_edge_quote_unread'))or not _same_observation(m,original)or m.get('_inventory_raw')!=original.get('_inventory_raw')):raise ValueError('live_window_parent_source_changed')
   elif(not _parent_marker_valid(m)or any(m.get(k)or m.get('_inventory_raw',{}).get(k)for k in('uncertain','uncertain_parts','sender_unknown','unrecognized','cut','quote_partial','quote_unknown','date_conflict'))):raise ValueError('live_window_marker_uncertain')
  first_pid=shared[0]['_parent_identity'];boundary=self.order.index(first_pid)
  source_observations={}
  for f in self.frames:
   r=_parent_request(f['plan'])
   for slot in f['plan']['capture']['slots']:
    pid=f['ids'][slot['id']]
    source_observations.setdefault(pid,[]).append({'manifest_path':f['plan']['manifest_path'],'manifest_sha256':f['plan']['manifest_sha256'],'slot_id':slot['id'],'screen':f['plan']['capture']['screen'],'deferred_before_model':slot['id']in r['deferred']})
  unresolved=[pid for pid in self.order if pid not in self.cache]
  if any(self.order.index(pid)>=boundary for pid in unresolved):return None
  pending={}
  for f in self.frames:
   for ob in f.get('top_gap_obligations',{}).values():pending[digest(ob)]=ob
   for resolution in f.get('top_gap_resolutions',{}).values():
    k=digest(resolution['obligation'])
    if k not in pending:raise ValueError('live_window_top_gap_resolution_without_source')
    pending.pop(k)
  if any(ob.get('following_parent_id')not in self.order or self.order.index(ob['following_parent_id'])>=boundary for ob in pending.values()):return None
  # Same-frame complete geometry of each real marker; complete raw and native
  # input binding are revalidated by audit, not accepted from a copied string.
  marker_sources=[]
  for i,m in enumerate(collected):
   if body(m):continue
   b=m['_physical_inventory'];mp=safe(b['manifest_path'])
   if filehash(mp)!=b['manifest_sha256']:raise ValueError('live_window_marker_manifest')
   c=json.loads(mp.read_text());g=next((g for g in c['gaps']if g['id']==b['slot_id']),None)
   if not g or not _marker_component(c,g):return None
   marker_sources.append({'index':i,'source':deepcopy(b),'component':_marker_component(c,g)})
  zero=self.frames[0]['plan']['capture'];bp=zero.get('bottom_seek_proof')
  if not bp or prove_bottom_seek(bp['captures'],zero['source_small'])!=bp:return None
  if audit:self.audit()
  from wechat_ops import _sig
  replay=[]
  for f in self.frames:replay=self.merge(f['items'],replay,_sig)
  if len(replay)!=len(collected)or any(_identity(a)!=_identity(b)or a.get('_parent_identity')!=b.get('_parent_identity')or a.get('_physical_inventory')!=b.get('_physical_inventory')or a.get('_inventory_raw')!=b.get('_inventory_raw')for a,b in zip(replay,collected)):raise ValueError('live_window_ordered_observations_changed')
  captures=[]
  for f in self.frames:
   c=f['plan']['capture'];interval=self.capture_intervals.get(c['source_small'])
   if interval and(interval['small_sha256']!=c['small_sha256']or interval['full_sha256']!=c['full_sha256']):raise ValueError('live_window_capture_source_changed')
   captures.append({'screen':c['screen'],'manifest_sha256':f['plan']['manifest_sha256'],'full_sha256':c['full_sha256'],'small_sha256':c['small_sha256'],'interval':deepcopy(interval),'time_status':'actual_screenshot_call'if interval else'not_recorded_in_original_source'})
  return {'policy':'verified_live_suffix_boundary_v1','status':'verified'if audit else'pending_final_audit','request_limit':limit,'reached_start':False,'shared_count_claimed':int(match.group(1)),'shared_parent_count_retained':len(shared),'live_parent_count':len(live),'actual_parent_count_retained':len(ids),'separator_index':end,'invitation_index':invite,'first_retained_parent_id':first_pid,'first_live_parent_id':live[0]['_parent_identity'],'last_live_parent_id':live[-1]['_parent_identity'],'ordered_parent_ids':ids,'ordered_observations_sha256':digest([{'identity':_identity(m),'binding':m['_physical_inventory'],'parent':m.get('_parent_identity')}for m in collected]),'boundary_marker_sources':marker_sources,'strictly_before_retained_deferred':[{'parent_id':pid,'observations':source_observations[pid]}for pid in unresolved],'strictly_before_retained_top_gaps':list(pending.values()),'captures':captures,'bottom_seek_proof_sha256':digest(bp),'absolute_dates_inferred':False,'downstream_five_source_review_required':True,'business_completion':False}


 def finish(self,collected,returned,limit):
  if self.pending is not None:raise ValueError('parent_uncommitted_capture')
  self.audit()
  scope=self.live_window(collected,limit,audit=False)
  if scope and(len(returned)!=len(collected)or any(_identity(a)!=_identity(b)or a.get('_physical_inventory')!=b.get('_physical_inventory')or a.get('_inventory_raw')!=b.get('_inventory_raw')or a.get('_parent_identity')!=b.get('_parent_identity')for a,b in zip(returned,collected))):raise ValueError('live_window_returned_suffix_changed')
  if self.needs_more_time_context()and not scope:raise ValueError('parent_unread_top_gap_time_context')
  self._check_top_gap_sequence(collected,returned)
  def ids(items):return[m.get('_parent_identity')for m in items if m['type']not in('time','system')]
  got=ids(collected);tail=ids(returned)
  if got!=[pid for pid in self.order if pid in self.cache]or any(pid not in self.cache for pid in tail):raise ValueError('parent_complete_inventory_not_preserved')
  for m in collected+returned:
   if m['type']in('time','system')and not _parent_marker_valid(m):raise ValueError('parent_marker_source_changed')
   if m['type']not in('time','system')and(not _complete_message(m,allow_sender_pending=True)or _identity(m)!=_identity(self.cache[m['_parent_identity']])):raise ValueError('parent_final_source_changed')
  if tail!=got[-limit:]:raise ValueError('parent_returned_not_exact_tail')
  returned_real=[m for m in returned if m['type']not in('time','system')]
  collected_real=[m for m in collected if m['type']not in('time','system')]
  if any(not _same_observation(a,b)or a.get('_inventory_raw')!=b.get('_inventory_raw')or not _complete_message(a,allow_sender_pending=True)for a,b in zip(returned_real,collected_real[-limit:])):raise ValueError('parent_returned_source_changed')
  for frame in self.frames:
   for edge in frame.get('bottom_name_obligations',{}).values():
    if edge['parent_id']not in got or edge['parent_id']not in self.cache:raise ValueError('parent_bottom_name_complete_origin_lost')
  unresolved=[pid for pid in self.order if pid not in self.cache]
  boundary=self.order.index(tail[0])if len(tail)>=limit or scope else None
  if any(boundary is None or self.order.index(pid)>=boundary for pid in unresolved):raise ValueError('parent_incomplete_obligation_inside_requested_window')
  if scope:scope['status']='verified'
  self._date_anchor_finished_sources=digest([{'identity':_identity(x),'binding':x.get('_physical_inventory'),'parent':x.get('_parent_identity')}for x in returned])
  pending_sender_ids=[pid for pid in got if _sender_pending_only(self.cache[pid])]
  if pending_sender_ids and len(pending_sender_ids)==len(got):raise ValueError('parent_no_verified_message_anchor')
  return{'policy':PARENT_POLICY,'status':'verified','complete_parent_count':len(got)-len(pending_sender_ids),'returned_parent_count':len(tail),'deferred_outside_requested_window':unresolved,'captures':len(self.frames),'business_completion':False,
   **({'sender_pending_parent_ids':pending_sender_ids}if pending_sender_ids else{}),**({'live_window_proof':scope}if scope else{})}

 def date_anchors(self,sources,finals,date_words):
  """Optional date-level provenance after the original full final audit.
  Only an independently read complete marker and body in the same original
  capture qualify. Missing/ambiguous/overnight evidence produces no anchor.
  """
  import message_date_anchor as dates
  if len(sources)!=len(finals)or getattr(self,'_date_anchor_finished_sources',None)!=digest([{'identity':_identity(x),'binding':x.get('_physical_inventory'),'parent':x.get('_parent_identity')}for x in sources]):raise ValueError('date_anchor_final_audit_missing')
  result={};checked={}
  for index,(m,final)in enumerate(zip(sources,finals)):
   if not dates.eligible(final)or any(final.get(k,'')!=m.get(k,'')for k in('type','sender','text','quote')):continue
   if date_words(final.get('text',''))and final.get('date_checked')is not True:continue
   b=m.get('_physical_inventory',{});pid=m.get('_parent_identity')
   fs=[f for f in self.frames if f['plan']['manifest_sha256']==b.get('manifest_sha256')]
   if len(fs)!=1 or not pid:continue
   f=fs[0];c=f['plan']['capture'];interval=self.capture_intervals.get(c['source_small'])
   if not interval or any(interval.get(k)!=c[k]for k in('small_sha256','full_sha256')):continue
   if c['screen']not in checked:
    if filehash(safe(f['plan']['manifest_path']))!=f['plan']['manifest_sha256']or any(filehash(safe(c[p]))!=c[k]for p,k in(('source_small','small_sha256'),('source_full','full_sha256'))):raise ValueError('date_anchor_capture_changed')
    checked[c['screen']]=True
   positions=[i for i,x in enumerate(f['items'])if x.get('_physical_inventory')==b and x.get('_parent_identity')==pid and _identity(x)==_identity(m)]
   if len(positions)!=1:continue
   prefix=f['items'][:positions[0]];times=[x for x in prefix if x.get('type')=='time']
   if not times:continue
   marker=times[-1];mb=marker.get('_physical_inventory',{})
   if mb.get('manifest_sha256')!=b.get('manifest_sha256')or marker.get('text')!=final.get('time_section')or not _parent_marker_valid(marker):continue
   gap=next((g for g in c['gaps']if g['id']==mb.get('slot_id')),None)
   if gap is None or not _marker_component(c,gap):continue
   if not _parent_marker_valid(marker)or filehash(safe(b['response_path']))!=b['response_sha256']:raise ValueError('date_anchor_response_changed')
   physical={'screen':c['screen'],'parent_id':pid,'body_slot':b['slot_id'],'marker_slot':mb['slot_id'],'manifest_sha256':b['manifest_sha256'],'body_response_sha256':b['response_sha256'],'marker_response_sha256':mb['response_sha256'],'body_identity_sha256':b['identity_sha256'],'marker_identity_sha256':mb['identity_sha256'],'full_sha256':c['full_sha256'],'small_sha256':c['small_sha256']}
   anchor=dates.make(final,Path(self.work).name,index,interval,physical)
   if anchor is not None:result[str(index)]=anchor
  return result

 def audit(self):
  """Recompute every capture and immutable response, including all-reused frames."""
  previous=None;cache={};order=[]
  for index,frame in enumerate(self.frames):
   plan=frame['plan'];c=plan['capture'];manifest=safe(plan['manifest_path']);r=_parent_request(plan)
   if filehash(manifest)!=plan['manifest_sha256']or json.loads(manifest.read_text())!=c or c['screen']!=index:raise ValueError('parent_audit_manifest')
   actual=detect(c['source_small'],partition_centers=c.get('gap_partition_policy')=='ordered_center_components_v1')
   if any(c.get(k)!=v for k,v in actual.items()):raise ValueError('parent_audit_capture_changed')
   if c.get('bottom_seek_proof'):
    if index!=0 or _bottom_noquote_slot(c,c['bottom_seek_proof'])!=c.get('fully_visible_end_noquote_slot'):raise ValueError('parent_audit_bottom_proof')
   elif c.get('fully_visible_end_noquote_slot'):raise ValueError('parent_audit_unbound_bottom_proof')
   mapping={};pairs=[];proof=None;tiny=None;bottom_tiny=None;bottom_quote=None;unread_media={};canonical_returns={}
   if previous:
    import screen_overlap
    pc=previous['plan']['capture'];proof=screen_overlap.prove_overlap(c['source_full'],pc['source_full'])
    if not proof:raise ValueError('parent_audit_overlap')
    for i,slot in enumerate(c['slots']):
     hits=[(j,n)for j,n in enumerate(pc['slots'])if _parent_pair(slot,n,proof,c,pc)]
     if len(hits)>1:raise ValueError('parent_audit_multiple_matches')
     if hits:
      j,n=hits[0]
      if not _parent_exact_pixels(c,pc,slot,n,proof):
       returned=_canonical_media_return(c,slot,cache.get(previous['ids'][n['id']]),previous,previous['ids'][n['id']])
       if returned:canonical_returns[slot['id']]=returned
       elif not _opaque_media_proof(c,slot,cache.get(previous['ids'][n['id']]),previous,previous['ids'][n['id']]):
        provisional=_unread_media_candidate(c,slot,previous,n,proof,cache)
        if not provisional:raise ValueError('parent_audit_component_pixels')
        unread_media[slot['id']]=provisional
      if _parent_complete_slot(c,slot)and _parent_complete_slot(pc,n)and not _parent_full_overlap(c,pc,slot,n,proof):raise ValueError('parent_audit_incomplete_shared_parent')
      pairs.append((i,j));mapping[slot['id']]=previous['ids'][n['id']]
    if len(pairs)<2 or len({j for i,j in pairs})!=len(pairs)or pairs!=sorted(pairs,key=lambda x:x[1]):raise ValueError('parent_audit_unique_order')
    tiny=_tiny_top_parent_resolution(c,previous,proof,pairs,cache,order)
    if tiny:
     pairs=[(tiny['current_index'],0),*pairs];mapping[tiny['current_slot_id']]=tiny['parent_id']
    bottom_tiny=_tiny_bottom_parent_resolution(c,previous,proof,pairs,cache)
    if bottom_tiny:
     pairs.append((bottom_tiny['current_index'],bottom_tiny['previous_index']));mapping[bottom_tiny['current_slot_id']]=bottom_tiny['parent_id']
    bottom_quote=_bottom_quote_parent_resolution(c,previous,proof,pairs,cache)
    if bottom_quote:
     pairs.append((bottom_quote['current_index'],bottom_quote['previous_index']));mapping[bottom_quote['current_slot_id']]=bottom_quote['parent_id']
   if bottom_quote!=r.get('bottom_quote_parent_resolution'):raise ValueError('parent_audit_bottom_quote_resolution_changed')
   if bottom_tiny!=r.get('tiny_bottom_parent_resolution'):raise ValueError('parent_audit_bottom_tiny_resolution_changed')
   if canonical_returns!=r.get('canonical_media_returns',{}):raise ValueError('parent_audit_canonical_media_return_changed')
   if unread_media!=r.get('unread_media_candidates',{}):raise ValueError('parent_audit_unread_media_changed')
   if tiny!=r.get('tiny_top_parent_resolution'):raise ValueError('parent_audit_tiny_top_resolution_changed')
   identities={slot['id']:mapping.get(slot['id'],digest({'job':self.work,'manifest':plan['manifest_sha256'],'slot':slot['id']}))for slot in c['slots']}
   if identities!=frame['ids']or identities!=r['parent_ids']or proof!=r['adjacent_pixel_proof']or [list(x)for x in pairs]!=r['ordered_slot_pairs']:raise ValueError('parent_audit_mapping_changed')
   sequence=[identities[slot['id']]for slot in c['slots']]
   if order:
    ks=[k for k in range(1,min(len(sequence),len(order))+1)if sequence[-k:]==order[:k]]
    if len(ks)!=1:raise ValueError('parent_audit_physical_window_gap')
    order=sequence[:-ks[0]]+order
   else:order=sequence
   expected={'requested':[],'reused':[],'deferred':[]};expected_media={}
   for slot in c['slots']:
    sid=slot['id'];pid=identities[sid]
    if pid in cache:
     location=({'mode':'exact_bottom_tiny_observation','proof':bottom_tiny}if bottom_tiny and sid==bottom_tiny['current_slot_id']else {'mode':'exact_bottom_quote_observation','proof':bottom_quote,'current_to_origin_dy':bottom_quote['current_to_origin_dy']}if bottom_quote and sid==bottom_quote['current_slot_id']else _parent_reuse_location(c,slot,cache[pid],previous,pid))
     if not location:
      media=_opaque_media_proof(c,slot,cache[pid],previous,pid)
      if not media:raise ValueError('parent_audit_reuse_source')
      if media['partial']:
       if r.get('reused_location_proofs',{}).get(sid)!={'mode':'unverified_media_partial','proof':media}or r['reused_sources'].get(sid)!=cache[pid]['_physical_inventory']:raise ValueError('parent_audit_partial_media_changed')
       expected['reused'].append(sid);continue
      expected['requested'].append(sid);expected_media[sid]=media;continue
     if location!=r.get('reused_location_proofs',{}).get(sid)or r['reused_sources'].get(sid)!=cache[pid]['_physical_inventory']:raise ValueError('parent_audit_reuse_source')
     expected['reused'].append(sid)
    elif _parent_complete_slot(c,slot):expected['requested'].append(sid)
    else:expected['deferred'].append(sid)
   if any(expected[k]!=r[k]for k in expected)or expected_media!=r.get('media_refresh',{}):raise ValueError('parent_audit_partition_changed')
   gap_expected=_marker_reuse_plan(c,previous,proof,identities)
   if any(r.get(k)!=v for k,v in gap_expected.items()):raise ValueError('parent_audit_gap_reuse_changed')
   if frame.get('bottom_name_obligations',{})!=r.get('bottom_name_obligations',{}):raise ValueError('parent_audit_bottom_name_observation_changed')
   accepted=frame['accepted_plan'];response=safe(accepted['response_path']);decoded=decode(json.loads(response.read_text()),accepted)
   gap_items={m['_physical_inventory']['slot_id']:deepcopy(m)for m in decoded if m['type']in('time','system')}
   for gid in r['reused_gaps']:
    witness=r['reused_gap_proofs'][gid]['previous_gap_id'];gap_items[gid]=deepcopy(previous['gap_items'][witness])
   expected_top=_validate_top_gap_markers(r.get('top_gap_resolutions',{}),{k:[v]for k,v in gap_items.items()},r['requested_gaps'])
   if frame.get('top_gap_obligations',{})!=r.get('top_gap_obligations',{})or frame.get('top_gap_resolutions',{})!=expected_top:raise ValueError('parent_audit_top_gap_obligation_changed')
   expected_markers=[gap_items[g['id']]for g in c['gaps']if g['id']in gap_items]
   if gap_items!=frame.get('gap_items')or expected_markers!=[m for m in frame['items']if m['type']in('time','system')]:raise ValueError('parent_audit_gap_items_changed')
   fresh=[m for m in decoded if m['type']not in('time','system')]
   if [m['_physical_inventory']['slot_id']for m in fresh]!=r['requested']:raise ValueError('parent_audit_response_coverage')
   _parent_names(c,identities,cache,{m['_physical_inventory']['slot_id']:m for m in fresh})
   for m in fresh:
    if not _complete_message(m,allow_sender_pending=True):raise ValueError('parent_audit_incomplete_response')
    sid=m['_physical_inventory']['slot_id'];pid=identities[sid]
    if sid in unread_media:_validate_unread_parent_fresh(m,unread_media[sid])
    if sid in expected_media:
     _validate_media_refresh(c,next(s for s in c['slots']if s['id']==sid),m,cache[pid],expected_media[sid])
     if frame.get('media_observations',{}).get(sid)!=m:raise ValueError('parent_audit_media_observation_changed')
    else:m['_parent_identity']=pid;cache[pid]=m
   if set(frame.get('media_observations',{}))!=set(expected_media):raise ValueError('parent_audit_media_coverage')
   previous=frame
  if order!=self.order or set(cache)!=set(self.cache)or any(not _same_observation(v,self.cache[k])for k,v in cache.items()):raise ValueError('parent_audit_cache_changed')
  return True

def _marker_component(c,gap):
 # Geometry memo only. The real private file and full ownership are checked
 # on every use, before lookup; no OCR, approval or model output is cached here.
 source=safe(c['source_full']);sha=filehash(source)
 if sha!=c['full_sha256']or gap not in c['gaps']:raise ValueError('parent_gap_capture_changed')
 key=(str(source),sha,digest(gap),c.get('viewport_bottom',2200))
 if key in _MARKER_COMPONENT_CACHE:return deepcopy(_MARKER_COMPONENT_CACHE[key])
 result=_marker_component_uncached(c,gap)
 if len(_MARKER_COMPONENT_CACHE)>=64:_MARKER_COMPONENT_CACHE.clear()
 _MARKER_COMPONENT_CACHE[key]=deepcopy(result)
 return deepcopy(result)


def _marker_component_uncached(c,gap):
 """A complete visible G component, not OCR and not its variable padding.
 Every non-background pixel in the full owned gap participates, including
 color and alpha. A boundary-touching/empty region is never reusable.
 """
 from wechat_ops import _png_rows
 import msg_geom
 path=safe(c['source_full'])
 if filehash(path)!=c['full_sha256']or gap not in c['gaps']:raise ValueError('parent_gap_capture_changed')
 w,h,bpp,rows=_png_rows(str(path));left,top,right,bottom=gap['box']
 if(w,h)!=(1080,2400)or bpp not in(3,4)or not(140<=left<right<=940 and 230<=top<bottom<=c.get('viewport_bottom',2200)):raise ValueError('parent_gap_geometry')
 ink=[]
 for y in range(top,bottom):
  for x in range(left,right):
   rgb=tuple(rows[y][x*bpp:x*bpp+3])
   if bpp==4 and rows[y][x*bpp+3]!=255:raise ValueError('parent_gap_alpha')
   if rgb!=msg_geom.BG:ink.append((x,y,*rgb))
 if not ink:return None
 box=[min(v[0]for v in ink),min(v[1]for v in ink),max(v[0]for v in ink)+1,max(v[1]for v in ink)+1]
 if box[0]<=left or box[1]<=top or box[2]>=right or box[3]>=bottom:return None
 pixels=b''.join(bytes(rows[y][x*bpp+k]for x in range(box[0],box[2])for k in range(3))for y in range(box[1],box[3]))
 return {'glyph_box':box,'rgb_sha256':hashlib.sha256(pixels).hexdigest(),
  'all_nonbackground_pixels':len(ink),'relative_ink_sha256':digest([(x-box[0],y-box[1],r,g,b)for x,y,r,g,b in ink]),
  'full_source_sha256':c['full_sha256'],'gap_box':gap['box'],'text_verified_by_pixels':False}

def _marker_component_pair(a,b,proof):
 if not a or not b:return False
 dy=proof['older_to_newer_dy'];ab=a['glyph_box'];bb=b['glyph_box'];area=proof['area']
 if [ab[0],ab[1]+dy,ab[2],ab[3]+dy]!=bb:return False
 if any(a[k]!=b[k]for k in('rgb_sha256','all_nonbackground_pixels','relative_ink_sha256')):return False
 if not(area['left']<=ab[0]<ab[2]<=area['right']):return False
 return(bool(proof['older_overlap'][0]<=ab[1]<ab[3]<=proof['older_overlap'][1])
  and bool(proof['newer_overlap'][0]<=bb[1]<bb[3]<=proof['newer_overlap'][1]))

def _marker_parent_boundaries(c,gap,identities):
 slots=c['slots'];position=next((i for i,s in enumerate(slots)if s['id']==gap['before']),len(slots))
 return {'before':identities[slots[position-1]['id']]if position else None,
  'after':identities[slots[position]['id']]if position<len(slots)else None}

def _bottom_name_observation(c,gap,previous,proof,identities):
 """Visible nickname and optional cut body prefix at the actual input boundary.
 It is neither an empty gap nor a time. Bind only to the unique next complete
 parent already independently read in this same job; no name is guessed.
 """
 if not previous or not proof or gap['before']!='END'or gap['box'][3]!=c.get('viewport_bottom'):return None
 pc=previous['plan']['capture'];dy=proof['older_to_newer_dy'];pr=_parent_request(previous['plan'])
 if(c['screen']!=pc['screen']+1 or Path(c['source_full']).parent!=Path(pc['source_full']).parent):return None
 left,top,right,bottom=gap['box'];preceding=identities[c['slots'][-1]['id']];hits=[]
 from wechat_ops import _png_rows
 a=_png_rows(c['source_full']);b=_png_rows(pc['source_full'])
 for index,slot in enumerate(pc['slots']):
  nc=slot.get('nickname_component')or{};sid=slot['id'];pid=previous['ids'][sid]
  if(index==0 or previous['ids'][pc['slots'][index-1]['id']]!=preceding
    or not _parent_complete_slot(pc,slot)or not nc.get('complete')
    or slot['body_box'][1]-dy<top or slot['body_box'][3]-dy<=bottom):continue
  box=nc['glyph_box'];visible=[box[0],max(top,box[1]-dy),box[2],min(bottom,box[3]-dy)]
  if not(left<visible[0]<visible[2]<right and top<=visible[1]<visible[3]<=bottom):continue
  body=slot['body_box'];visible_body=None
  if body[1]-dy<bottom:
   visible_body=[body[0],body[1]-dy,body[2],bottom]
   if not(left<visible_body[0]<visible_body[2]<right and visible[3]<=visible_body[1]<bottom):continue
  records=[m for m in previous['items']if m.get('_parent_identity')==pid]
  if len(records)!=1 or not _complete_message(records[0]):continue
  source=records[0];binding=source['_physical_inventory'];origin_path=safe(binding['manifest_path'])
  if filehash(origin_path)!=binding['manifest_sha256']:continue
  origin=json.loads(origin_path.read_text());oslot=next((s for s in origin['slots']if s['id']==binding['slot_id']),None)
  if not oslot or Path(origin['source_full']).parent!=Path(c['source_full']).parent:continue
  if visible_body and not _parent_complete_slot(origin,oslot):continue
  if sid in pr.get('media_refresh',{}):
   media=pr['media_refresh'][sid]
   if media.get('origin_binding')!=binding:continue
   prior_dy=media['physical_position_proof']['older_to_newer_dy']
  elif sid in pr['requested']:
   if binding['manifest_path']!=previous['plan']['manifest_path']or binding['slot_id']!=sid:continue
   prior_dy=0
  elif sid in pr['reused']:prior_dy=pr['reused_location_proofs'][sid].get('current_to_origin_dy')
  else:continue
  if type(prior_dy)is not int:continue
  total=dy+prior_dy;on=oslot.get('nickname_component')or{}
  if not on.get('complete')or[box[0],box[1]+prior_dy,box[2],box[3]+prior_dy]!=on['glyph_box']:continue
  o=_png_rows(origin['source_full']);good=True;ink=[]
  for y in range(top,bottom):
   for x in range(left,right):
    current=a[3][y][x*a[2]:x*a[2]+3]
    within=(visible[0]<=x<visible[2]and visible[1]<=y<visible[3])or bool(visible_body and visible_body[0]<=x<visible_body[2]and visible_body[1]<=y<visible_body[3])
    if within:
     if not(0<=y+dy<b[1]and 0<=y+total<o[1]):good=False;break
     expect=b[3][y+dy][x*b[2]:x*b[2]+3];original=o[3][y+total][x*o[2]:x*o[2]+3]
     if current!=expect or current!=original:good=False;break
     if tuple(current)!=(237,237,237):ink.append([x,y,list(current)])
    elif tuple(current)!=(237,237,237):good=False;break
    if visible_body:
     # The full owned G, including the native tail beyond the global ROI, must
     # also match the immediately previous frame. No omitted padding pixels.
     if not(0<=y+dy<b[1])or current!=b[3][y+dy][x*b[2]:x*b[2]+3]:good=False;break
     if b[2]==4 and b[3][y+dy][x*b[2]+3]!=255:good=False;break
     if within and o[2]==4 and o[3][y+total][x*o[2]+3]!=255:good=False;break
    if a[2]==4 and a[3][y][x*a[2]+3]!=255:good=False;break
   if not good:break
  if not good:continue
  tiny_name_proof={}
  if len(ink)<8:
   # A single native prefix row is not an identity anchor. The already-proven
   # adjacent motion, ordered next complete parent and immutable full origin
   # establish ownership; every owned pixel must agree with both full sources.
   # Keep the existing >=8 path unchanged. Never classify this prefix empty.
   if(not ink or visible_body or visible[1]!=bottom-1 or visible[3]!=bottom
      or box[1]-dy!=visible[1]or box[3]-dy<=bottom
      or body[1]-dy<bottom or not _parent_complete_slot(origin,oslot)):continue
   if any(filehash(v['source_full'])!=v['full_sha256']for v in(c,pc,origin)):continue
   prefix_exact=True
   for y in range(top,bottom):
    if not(0<=y+dy<b[1]and 0<=y+total<o[1]):prefix_exact=False;break
    for x in range(left,right):
     cur=a[3][y][x*a[2]:x*a[2]+3]
     prior=b[3][y+dy][x*b[2]:x*b[2]+3]
     canonical=o[3][y+total][x*o[2]:x*o[2]+3]
     if(cur!=prior or cur!=canonical
        or b[2]==4 and b[3][y+dy][x*b[2]+3]!=255
        or o[2]==4 and o[3][y+total][x*o[2]+3]!=255):prefix_exact=False;break
    if not prefix_exact:break
   if not prefix_exact:continue
   tiny_name_proof={'native_nickname_prefix_row_only':True,
    'whole_owned_gap_exact_to_previous_and_origin':True,
    'complete_origin_body_required':True,'body_text_inferred':False,
    'pixel_count_is_not_identity_anchor':True}
  hits.append({'status':'resolved_to_prior_complete_parent','kind':'bottom_nickname_cut_body_prefix'if visible_body else'bottom_nickname_body_offscreen',
   'parent_id':pid,'previous_slot':sid,'current_visible_box':visible,'current_gap_box':gap['box'],
   'actual_viewport_bottom':bottom,'current_to_origin_dy':total,'visible_ink_sha256':digest(ink),'visible_ink_pixels':len(ink),
   **tiny_name_proof,'original_source':deepcopy(binding),'previous_manifest_sha256':previous['plan']['manifest_sha256'],
   'adjacent_pixel_proof_sha256':digest(proof),'current_source_sha256':c['full_sha256'],
   **({'current_body_visible_box':visible_body,'body_fragment_only':True,'body_text_inferred':False,
    'whole_owned_gap_exact_to_previous':True,'complete_origin_body_required':True}if visible_body else{}),
   'pixels_past_global_anchor_area':max(0,(bottom if visible_body else visible[3])-proof['older_overlap'][1]),
   'outside_anchor_pixels_independently_compared_to_original':True,'new_business_message':False,'sender_inferred':False})
 if len(hits)>1:raise ValueError('parent_bottom_nickname_ambiguous')
 return hits[0]if hits else None

def _top_gap_fragment(c,gap,identities):
 import read_input_board
 return read_input_board.top_gap_fragment(c,gap,identities,safe(c['source_full']).read_bytes())

def _top_gap_owned_background(c,pc,gap,pg,previous,identities,proof):
 """Bridge only a detector-scale blank margin before the same following parent.
 Compare the old owned tail in full; no date/text or pixel tolerance is inferred.
 """
 from wechat_ops import _png_rows
 dy=proof['older_to_newer_dy'];left,top,right,bottom=pg['box'];nl,nt,nr,nb=gap['box']
 extra=bottom-(nb+dy)
 if extra<=0:return None
 a=_png_rows(str(safe(c['source_full'])));b=_png_rows(str(safe(pc['source_full'])))
 sm=_png_rows(str(safe(c['source_small'])));pm=_png_rows(str(safe(pc['source_small'])))
 if(a[:2]!=(1080,2400)or b[:2]!=(1080,2400)or sm[:2]!=(540,1200)or pm[:2]!=(540,1200)
    or filehash(c['source_small'])!=c['small_sha256']or filehash(pc['source_small'])!=pc['small_sha256']):return None
 scale=a[0]//sm[0]
 if a[1]//sm[1]!=scale or b[0]//pm[0]!=scale or b[1]//pm[1]!=scale or not 0<extra<=scale:return None
 current=[s for s in c['slots']if s['id']==gap['before']];prior=[s for s in pc['slots']if s['id']==pg['before']]
 if len(current)!=1 or len(prior)!=1:return None
 cs,ps=current[0],prior[0]
 if identities.get(cs['id'])!=previous['ids'].get(ps['id']):return None
 # G ends at the detector-owned nickname search band, not the nickname
 # glyph. Glyph bounds remain the separate strict identity checked below.
 def owned_top(s):
  name=s.get('nickname');component=s.get('nickname_component')or{}
  if name:
   box=name.get('box');search=component.get('search_box')
   if(not component.get('complete')or not box or search!=box
      or box[3]!=s['body_box'][1]or box[0]>component['glyph_box'][0]
      or box[1]>component['glyph_box'][1]or box[2]<component['glyph_box'][2]
      or box[3]<component['glyph_box'][3]):return None
   return box[1]
  return _parent_extent(s)[0]
 if(nb!=owned_top(cs)or bottom!=owned_top(ps)
    or not _parent_complete_slot(c,cs)or not _parent_complete_slot(pc,ps)
    or not _parent_pair(cs,ps,proof,c,pc)or not _parent_exact_pixels(c,pc,cs,ps,proof)):return None
 # The disputed rows must be wholly background in BOTH native images.
 # Even one gray glyph, antialiased edge, color or transparent pixel rejects.
 old_top=nb+dy;new_bottom=bottom-dy
 if not(0<=old_top<bottom<=b[1]and 0<=nb<new_bottom<=a[1]):return None
 for y in range(old_top,bottom):
  for x in range(left,right):
   for pixels,yy in((a,y-dy),(b,y)):
    channels=pixels[2];row=pixels[3][yy]
    if tuple(row[x*channels:x*channels+3])!=(237,237,237)or(channels==4 and row[x*channels+3]!=255):return None
 return {'kind':'detector_scale_owned_background_v1','native_pixels_per_detector_pixel':scale,
  'following_parent_id':identities[cs['id']],'previous_slot':ps['id'],'current_slot':cs['id'],
  'previous_native_box':[left,old_top,right,bottom],'current_native_box':[left,nb,right,new_bottom],
  'exact_background_pixels':extra*(right-left),'whole_old_gap_still_compared':True,
  'current_full_sha256':c['full_sha256'],'previous_full_sha256':pc['full_sha256'],
  'current_small_sha256':c['small_sha256'],'previous_small_sha256':pc['small_sha256'],'pixel_tolerance_added':False,
  **({'following_owned_boundary_kind':'complete_nickname_search_region',
   'current_nickname_search_box':deepcopy(cs['nickname']['box']),
   'previous_nickname_search_box':deepcopy(ps['nickname']['box']),
   'nickname_glyph_identity_unchanged':True}if cs.get('nickname')else{})}

def _top_gap_resolutions(c,previous,proof,identities):
 """Resolve an unread crop only against the next independently readable G.
 The original fragment remains immutable. Exact pixels establish placement,
 not date/type/text; accept still requires the new complete raw marker.
 """
 if not previous:return {}
 pr=_parent_request(previous['plan']);pending=pr.get('top_gap_obligations',{})
 if not pending:return {}
 pc=previous['plan']['capture']
 if not proof or c['screen']!=pc['screen']+1 or Path(c['source_full']).parent!=Path(pc['source_full']).parent:raise ValueError('parent_top_gap_resolution_scope')
 from wechat_ops import _png_rows
 pw,ph,pb,prows=_png_rows(str(safe(pc['source_full'])));cw,ch,cb,crows=_png_rows(str(safe(c['source_full'])))
 if (pw,ph)!=(1080,2400)or(cw,ch)!=(1080,2400):raise ValueError('parent_top_gap_dimensions')
 dy=proof['older_to_newer_dy'];resolved={}
 for old_gid,obligation in pending.items():
  pg=next((g for g in pc['gaps']if g['id']==old_gid),None)
  if not pg or _top_gap_fragment(pc,pg,previous['ids'])!=obligation:raise ValueError('parent_top_gap_original_changed')
  hits=[]
  for gap in c['gaps']:
   component=_marker_component(c,gap)
   bounds=_marker_parent_boundaries(c,gap,identities)
   if not component or bounds['after']!=obligation['following_parent_id']:continue
   left,top,right,bottom=pg['box'];nl,nt,nr,nb=gap['box']
   # The entire old owned region, including background, is in the proven
   # adjacent overlap. A complete successor may reveal missing upper ink OR
   # prove that the first visible ink already sat exactly on the old boundary.
   # Its own surrounding background is independently required by _marker_component.
   if not(nl<=left<right<=nr and nt+dy<top<bottom):continue
   padding=None
   if bottom>nb+dy:
    padding=_top_gap_owned_background(c,pc,gap,pg,previous,identities,proof)
    if not padding:continue
   if not(proof['area']['left']<=left<right<=proof['area']['right']and proof['newer_overlap'][0]<=top<bottom<=proof['newer_overlap'][1]and proof['older_overlap'][0]<=top-dy<bottom-dy<=proof['older_overlap'][1]):continue
   if not(component['glyph_box'][1]+dy<=top and component['glyph_box'][3]+dy==obligation['fragment_box'][3]):continue
   if any(prows[y][x*pb:x*pb+3]!=crows[y-dy][x*cb:x*cb+3]for y in range(top,bottom)for x in range(left,right)):continue
   hits.append((gap,component,bounds,padding))
  if len(hits)!=1:raise ValueError('parent_top_gap_complete_successor_not_unique')
  gap,component,bounds,padding=hits[0]
  resolved[old_gid]={'obligation':deepcopy(obligation),'original_manifest_path':previous['plan']['manifest_path'],
   'original_manifest_sha256':previous['plan']['manifest_sha256'],'original_request_sha256':previous['plan']['parent_request_sha256'],
   'complete_gap_id':gap['id'],'following_gap_ids':[g['id']for g in c['gaps'][c['gaps'].index(gap)+1:]if g['before']==gap['before']],'complete_component':component,'parent_boundaries':bounds,
   'adjacent_pixel_proof_sha256':digest(proof),'current_to_previous_dy':dy,
   'full_old_visible_gap_compared':True,'date_or_type_inferred':False,**({'owned_background_extension':padding}if padding else{})}
 return resolved


def _validate_top_gap_markers(resolutions,markers,requested):
 result={}
 for gid,resolution in resolutions.items():
  current=resolution['complete_gap_id'];items=markers.get(current,[])
  if current not in requested or len(items)!=1:raise ValueError('parent_top_gap_fresh_marker_missing')
  marker=items[0]
  if marker.get('type')not in('time','system')or not _parent_marker_valid(marker):raise ValueError('parent_top_gap_fresh_marker_invalid')
  following=[]
  for following_gid in resolution.get('following_gap_ids',[]):
   for following_marker in markers.get(following_gid,[]):
    if not _parent_marker_valid(following_marker):raise ValueError('parent_top_gap_following_marker_changed')
    following.append(deepcopy(following_marker['_physical_inventory']))
  result[gid]={**deepcopy(resolution),'complete_marker_source':deepcopy(marker['_physical_inventory']),'following_marker_sources':following}
 return result

def _marker_reuse_plan(c,previous,proof,identities):
 """Prospective same-job ordered location reuse, never a text-based repair.
 Each hop and the immutable original complete glyphs must match exactly.
 Empty, uncertain, changed, clipped or unproved regions remain fresh.
 """
 requested=[];reused=[];sources={};proofs={};pairs=[];edge_gaps=[];name_obligations={};deferred_top=[];top_obligations={}
 pc=previous['plan']['capture']if previous else None
 if previous and(c['screen']!=pc['screen']+1 or Path(c['source_full']).parent!=Path(pc['source_full']).parent):raise ValueError('parent_gap_job_or_sequence')
 resolutions=_top_gap_resolutions(c,previous,proof,identities)
 must_read={x['complete_gap_id']for x in resolutions.values()}
 current={g['id']:_marker_component(c,g)for g in c['gaps']}
 prior={g['id']:_marker_component(pc,g)for g in pc['gaps']}if previous else{}
 for i,gap in enumerate(c['gaps']):
  gid=gap['id'];component=current[gid];hits=[]
  if gid in must_read:requested.append(gid);continue
  if previous and proof and component:
   for j,pg in enumerate(pc['gaps']):
    source=previous.get('gap_items',{}).get(pg['id'])
    if source and _marker_component_pair(component,prior[pg['id']],proof):
     bounds=_marker_parent_boundaries(c,gap,identities);pbounds=_marker_parent_boundaries(pc,pg,previous['ids'])
     both=[k for k in('before','after')if bounds[k]is not None and pbounds[k]is not None]
     if both and all(bounds[k]==pbounds[k]for k in both):hits.append((j,pg,source))
  if len(hits)>1:raise ValueError('parent_gap_multiple_physical_matches')
  if not hits:
   edge=_bottom_name_observation(c,gap,previous,proof,identities)
   if edge:edge_gaps.append(gid);name_obligations[gid]=edge
   else:
    top_fragment=_top_gap_fragment(c,gap,identities)
    if top_fragment:deferred_top.append(gid);top_obligations[gid]=top_fragment
    else:requested.append(gid)
   continue
  j,pg,source=hits[0]
  if not _parent_marker_valid(source):raise ValueError('parent_gap_source_changed')
  raw=source['_inventory_raw']
  if raw.get('uncertain',False)is not False or raw.get('uncertain_parts',[])!=[]:raise ValueError('parent_gap_uncertain_source')
  binding=source['_physical_inventory'];mp=safe(binding['manifest_path'])
  if filehash(mp)!=binding['manifest_sha256']:raise ValueError('parent_gap_origin_manifest_changed')
  origin=json.loads(mp.read_text());og=next((x for x in origin['gaps']if x['id']==binding['slot_id']),None)
  if not og or raw.get('gap_id')!=og['id']or Path(origin['source_full']).parent!=Path(c['source_full']).parent:raise ValueError('parent_gap_origin_scope')
  pr=_parent_request(previous['plan'])
  if pg['id']in pr.get('requested_gaps',pr['required_gaps']):
   if binding['manifest_path']!=previous['plan']['manifest_path']or binding['slot_id']!=pg['id']:raise ValueError('parent_gap_origin_not_requested')
   prior_dy=0
  elif pg['id']in pr.get('reused_gaps',[]):
   old=pr['reused_gap_proofs'][pg['id']]
   if pr['reused_gap_sources'][pg['id']]!=binding or type(old.get('current_to_origin_dy'))is not int:raise ValueError('parent_gap_origin_chain')
   prior_dy=old['current_to_origin_dy']
  else:raise ValueError('parent_gap_previous_coverage')
  total=proof['older_to_newer_dy']+prior_dy
  endpoint={'area':proof['area'],'older_to_newer_dy':total,
   'older_overlap':[max(230,230-total),min(2200,2200-total)],
   'newer_overlap':[max(230,230+total),min(2200,2200+total)]}
  original=_marker_component(origin,og)
  if not _marker_component_pair(component,original,endpoint):raise ValueError('parent_gap_origin_pixels_changed')
  pairs.append((i,j));reused.append(gid);sources[gid]=deepcopy(binding)
  proofs[gid]={'previous_gap_id':pg['id'],'previous_manifest_path':previous['plan']['manifest_path'],
   'previous_manifest_sha256':previous['plan']['manifest_sha256'],'adjacent_pixel_proof_sha256':digest(proof),
   'current_component':component,'previous_component':prior[pg['id']],'original_component':original,
   'current_parent_boundaries':_marker_parent_boundaries(c,gap,identities),'previous_parent_boundaries':_marker_parent_boundaries(pc,pg,previous['ids']),
   'current_to_origin_dy':total,'origin_pixel_mapping':endpoint,'original_response_unchanged':True}
 if len({j for i,j in pairs})!=len(pairs)or pairs!=sorted(pairs,key=lambda x:x[1]):raise ValueError('parent_gap_not_unique_ordered')
 return {'requested_gaps':requested,'reused_gaps':reused,'reused_gap_sources':sources,'reused_gap_proofs':proofs,'edge_gaps':edge_gaps,'bottom_name_obligations':name_obligations,'deferred_top_gaps':deferred_top,'top_gap_obligations':top_obligations,'top_gap_resolutions':resolutions}

def _parent_marker_quality(m):
 # The marker schema permits omitted optional quality fields. Decode validates
 # their exact types: absence means false/[], never an unknown or a waiver.
 # Preserve every raw record and all positive/nonempty/conflict information.
 defaults={'uncertain':False,'uncertain_parts':[]}
 return digest({k:m.get(k,defaults.get(k))for k in('uncertain','uncertain_parts','date_conflict','quote_conflict','sender_unknown','unrecognized')})

def _parent_reuse_proof(c,slot,source):
 """Every currently visible component must belong to the original full parent.
 A physical fragment may reference that full source; it never rewrites its raw.
 """
 import screen_overlap
 binding=source['_physical_inventory'];sc=json.loads(safe(binding['manifest_path']).read_text());ss=next(x for x in sc['slots']if x['id']==binding['slot_id'])
 proof=screen_overlap.prove_overlap(c['source_full'],sc['source_full'])
 if not proof or not _parent_pair(slot,ss,proof,c,sc)or not _parent_exact_pixels(c,sc,slot,ss,proof):return None
 if slot.get('quote')and not ss.get('quote'):return None
 if _parent_complete_slot(c,slot)and bool(slot.get('quote'))!=bool(ss.get('quote')):return None
 lo,hi=proof['older_overlap'];top,bottom=_parent_extent(slot)
 if not lo-2<=top<bottom<=hi+2:return None
 if _parent_complete_slot(c,slot)and not _parent_full_overlap(c,sc,slot,ss,proof):return None
 return proof

def _bottom_quote_parent_resolution(c,previous,proof,matches,cache):
 """Attach a cut quote to its already read complete parent, not from quote text.
 A detector-rounding edge can straddle the existing eight-row quote threshold.
 Complete body/name and every native visible pixel still need exact sources.
 """
 if not previous or not proof or len(matches)<2 or not c['slots']:return None
 if len({i for i,j in matches})!=len(matches)or len({j for i,j in matches})!=len(matches)or matches!=sorted(matches)or matches!=sorted(matches,key=lambda x:x[1]):return None
 pc=previous['plan']['capture'];pr=_parent_request(previous['plan']);slot=c['slots'][-1];q=slot.get('quote');nc=slot.get('nickname_component')or{}
 if(c['screen']!=pc['screen']+1 or Path(c['source_full']).parent!=Path(pc['source_full']).parent
    or len(c['slots'])-1 in {i for i,j in matches}or slot.get('body_unobserved')or slot.get('body_cut')
    or slot.get('side')!='left'or slot.get('component_coverage',{}).get('body')!='complete'
    or not q or q.get('cut')is not True or slot.get('quote_unknown')or not slot.get('nickname')
    or not nc.get('complete')or slot.get('nickname_edge_observation')):return None
 from wechat_ops import _png_rows
 captures=[]
 for cap in(c,pc):
  if filehash(safe(cap['source_full']))!=cap['full_sha256']or filehash(safe(cap['source_small']))!=cap['small_sha256']:return None
  full=_png_rows(cap['source_full']);small=_png_rows(cap['source_small'])
  if full[:2]!=(1080,2400)or small[:2]!=(540,1200):return None
  captures.append(full)
 if proof.get('older_sha256')!=c['full_sha256']or proof.get('newer_sha256')!=pc['full_sha256']:return None
 dy=proof['older_to_newer_dy'];lo,hi=proof['newer_overlap'];bottom=c['viewport_bottom'];left,right=proof['area']['left'],proof['area']['right']
 if not q['box'][1]<q['box'][3]<=bottom or q['box'][3]<bottom-4:return None
 anchors=[]
 for i,j in matches:
  a,b=c['slots'][i],pc['slots'][j];pid=previous['ids'][b['id']]
  if(pid in cache and _complete_message(cache[pid])and _parent_complete_slot(c,a)and _parent_complete_slot(pc,b)
     and _parent_full_overlap(c,pc,a,b,proof)and _parent_exact_pixels(c,pc,a,b,proof)):anchors.append([i,j])
 if len(anchors)<2:return None
 candidates=[]
 for j,n in enumerate(pc['slots']):
  pid=previous['ids'][n['id']];source=cache.get(pid);nq=n.get('quote')
  if(j in {jj for ii,jj in matches}or j<=max(jj for ii,jj in matches)or not source
     or source.get('_parent_identity')!=pid or source.get('type')!='text'or not source.get('text')
     or not _complete_message(source)or not _parent_complete_slot(pc,n)or not nq or nq.get('cut')
     or n.get('quote_unknown')or _parent_pair(slot,n,proof,c,pc)):continue
  av=[q['box'][0],max(q['box'][1]+dy,lo),q['box'][2],min(q['box'][3]+dy,hi)]
  bv=[nq['box'][0],max(nq['box'][1],lo),nq['box'][2],min(nq['box'][3],hi)]
  lengths=[av[3]-av[1],bv[3]-bv[1]]
  if not 0<min(lengths)<8<=max(lengths)or any(abs(x-y)>2 for x,y in zip(av,bv)):continue
  # Quote-free copies are only an identity precondition; actual quote pixels
  # are checked below against both independent complete observations.
  a,b=deepcopy(slot),deepcopy(n);a['quote']=None;b['quote']=None
  if not _parent_pair(a,b,proof,c,pc)or not _parent_exact_pixels(c,pc,slot,n,proof):continue
  if not lo<=nc['glyph_box'][1]+dy<slot['body_box'][3]+dy<=hi:return None
  records=[m for m in previous['items']if m.get('_parent_identity')==pid]
  if len(records)!=1 or not _same_observation(source,records[0]):continue
  binding=source['_physical_inventory']
  if n['id']in pr['requested']:
   if binding['manifest_path']!=previous['plan']['manifest_path']or binding['slot_id']!=n['id']:continue
   prior_dy=0
  elif n['id']in pr['reused']:
   if pr['reused_sources'].get(n['id'])!=binding:continue
   prior_dy=pr.get('reused_location_proofs',{}).get(n['id'],{}).get('current_to_origin_dy')
   if type(prior_dy)is not int:continue
  else:continue
  mp=safe(binding['manifest_path'])
  if filehash(mp)!=binding['manifest_sha256']:continue
  origin=json.loads(mp.read_text());hits=[s for s in origin['slots']if s['id']==binding['slot_id']]
  if len(hits)!=1 or Path(origin['source_full']).parent!=Path(c['source_full']).parent:continue
  oslot=hits[0];oq=oslot.get('quote');on=oslot.get('nickname_component')or{};total=dy+prior_dy
  if not _parent_complete_slot(origin,oslot)or not oq or oq.get('cut')or not on.get('complete'):continue
  if[nc['glyph_box'][0],nc['glyph_box'][1]+total,nc['glyph_box'][2],nc['glyph_box'][3]+total]!=on['glyph_box']or nc['glyph_sha256']!=on['glyph_sha256']:continue
  if any(abs(slot['body_box'][i]+(total if i in(1,3)else 0)-oslot['body_box'][i])>2 for i in range(4)):continue
  if any(abs(q['box'][i]+(total if i==1 else 0)-oq['box'][i])>2 for i in(0,1,2)):continue
  top=slot['nickname']['box'][1]
  if not(top+dy>=n['nickname']['box'][1]-2 and bottom+dy<nq['box'][3]and top+total>=oslot['nickname']['box'][1]-2 and bottom+total<oq['box'][3]):continue
  po=_png_rows(origin['source_full']);pa,pb=captures
  if not(0<=top<bottom<=pa[1]and 0<=top+dy<bottom+dy<=pb[1]and 0<=top+total<bottom+total<=po[1]):continue
  exact=True
  for y in range(top,bottom):
   for x in range(left,right):
    values=[p[3][yy][x*p[2]:x*p[2]+3]for p,yy in((pa,y),(pb,y+dy),(po,y+total))]
    if values[0]!=values[1]or values[0]!=values[2]or any(p[2]==4 and p[3][yy][x*p[2]+3]!=255 for p,yy in((pa,y),(pb,y+dy),(po,y+total))):exact=False;break
   if not exact:break
  if not exact:continue
  candidates.append({'kind':'exact_bottom_quote_known_parent_v1','parent_id':pid,'current_slot_id':slot['id'],
   'current_index':len(c['slots'])-1,'previous_slot_id':n['id'],'previous_index':j,
   'current_full_sha256':c['full_sha256'],'visible_native_roi':[left,top,right,bottom],
   'previous_native_roi':[left,top+dy,right,bottom+dy],'origin_native_roi':[left,top+total,right,bottom+total],
   'current_to_origin_dy':total,'exact_pixels':(bottom-top)*(right-left),'current_quote_shared_box':av,'previous_quote_shared_box':bv,
   'actual_input_edge_checked':True,'other_complete_anchor_pairs':anchors,'adjacent_pixel_proof_sha256':proof['proof_sha256'],
   'previous_manifest_path':previous['plan']['manifest_path'],'previous_manifest_sha256':previous['plan']['manifest_sha256'],
   'previous_request_path':previous['plan']['parent_request_path'],'previous_request_sha256':previous['plan']['parent_request_sha256'],
   'canonical_source':deepcopy(binding),'original_canonical_source_unchanged':True,
   'current_quote_content_inferred':False,'current_remains_partial':True})
 return candidates[0]if len(candidates)==1 else None

def _parent_reuse_location(c,slot,source,previous,parent_id):
 """Keep the original OCR source; prove its current location through the
 immediately previous audited observation when the origin is now too distant.
 Each hop needs a complete predecessor and all current visible components.
 """
 # Opaque bottom-cut images need the actual native input boundary, not the
 # global motion ROI plus detector rounding. The media path below checks all
 # visible pixels and separately validates a complete predecessor for zero diff.
 if(slot.get('component_coverage',{}).get('body')=='bottom_cut'and slot.get('body_cut')
    and slot.get('geometry',{}).get('cut')and source.get('type')=='image'):return None
 binding=source['_physical_inventory'];origin=json.loads(safe(binding['manifest_path']).read_text())
 if str(Path(c['source_full']).parent)!=str(Path(origin['source_full']).parent):return None
 direct=_parent_reuse_proof(c,slot,source)
 if direct:return {'mode':'origin','proof':direct,'current_to_origin_dy':direct['older_to_newer_dy']}
 if not previous or not _complete_message(source,allow_sender_pending=True):return None
 pc=previous['plan']['capture']
 if(c['screen']!=pc['screen']+1 or
  len({str(Path(x['source_full']).parent)for x in(c,pc,origin)})!=1):return None
 hits=[s for s in pc['slots']if previous['ids'].get(s['id'])==parent_id]
 records=[m for m in previous['items']if m.get('_parent_identity')==parent_id]
 if len(hits)!=1 or len(records)!=1 or not _same_observation(source,records[0]):return None
 witness=hits[0]
 if not _parent_complete_slot(pc,witness):return None
 import screen_overlap
 proof=screen_overlap.prove_overlap(c['source_full'],pc['source_full'])
 if not proof or not _parent_pair(slot,witness,proof,c,pc)or not _parent_exact_pixels(c,pc,slot,witness,proof):return None
 if slot.get('quote')and not witness.get('quote'):return None
 if _parent_complete_slot(c,slot)and bool(slot.get('quote'))!=bool(witness.get('quote')):return None
 lo,hi=proof['older_overlap'];top,bottom=_parent_extent(slot)
 if not lo-2<=top<bottom<=hi+2:return None
 if _parent_complete_slot(c,slot)and not _parent_full_overlap(c,pc,slot,witness,proof):return None
 pr=_parent_request(previous['plan'])
 if witness['id']in pr['requested']:
  if binding['manifest_path']!=previous['plan']['manifest_path']or binding['slot_id']!=witness['id']:return None
  prior_dy=0
 elif witness['id']in pr['reused']:
  prior=pr.get('reused_location_proofs',{}).get(witness['id'],{})
  prior_dy=prior.get('current_to_origin_dy')
  if type(prior_dy)is not int:return None
 else:return None
 total=proof['older_to_newer_dy']+prior_dy
 original_slot=next(s for s in origin['slots']if s['id']==binding['slot_id'])
 # This is a coordinate composition, not a fabricated endpoint global proof.
 # Recheck the whole currently visible parent against the immutable origin.
 endpoint={'area':proof['area'],'older_to_newer_dy':total,
  'older_overlap':[max(230,230-total),min(2200,2200-total)],
  'newer_overlap':[max(230,230+total),min(2200,2200+total)]}
 lo,hi=endpoint['older_overlap'];top,bottom=_parent_extent(slot)
 if not lo-2<=top<bottom<=hi+2:return None
 if not _parent_pair(slot,original_slot,endpoint,c,origin)or not _parent_exact_pixels(c,origin,slot,original_slot,endpoint):return None
 if slot.get('quote')and not original_slot.get('quote'):return None
 if _parent_complete_slot(c,slot)and not _parent_full_overlap(c,origin,slot,original_slot,endpoint):return None
 return {'mode':'adjacent_complete_witness','proof':proof,'parent_id':parent_id,
  'current_to_origin_dy':total,'origin_visible_component_pixel_mapping':endpoint,
  'witness_manifest_path':previous['plan']['manifest_path'],
  'witness_manifest_sha256':previous['plan']['manifest_sha256'],'witness_slot':witness['id'],
  'original_source':deepcopy(binding),'original_response_unchanged':True}

def _parent_names(c,identities,cache,fresh):
 names={}
 for slot in c['slots']:
  signature=slot.get('nickname_signature');m=fresh.get(slot['id'])or cache.get(identities[slot['id']])
  if not signature or not slot.get('nickname')or m is None or _sender_pending_only(m):continue
  name=m['_inventory_raw'].get('name')
  if signature in names and names[signature]!=name:raise ValueError('inventory_same_nickname_pixels_conflict')
  names[signature]=name

def _parent_marker_valid(m):
 try:
  b=m['_physical_inventory'];p=safe(b['response_path']);raw=json.loads(p.read_text())[b['observation_index']]
  return(filehash(p)==b['response_sha256']and raw==m['_inventory_raw']and raw['type']==m['type']
   and raw['text']==m['text']and digest(_identity(m))==b['identity_sha256']and _parent_marker_quality(raw)==_parent_marker_quality(m))
 except(KeyError,ValueError,IndexError,OSError,TypeError):return False


def _gap_is_blank(c,gap):
 """Only exact background is empty. Non-background pixels cannot be discarded.
 G ends before the next owned nickname band and starts after the preceding
 body/quote. Its x=140..940 excludes avatars. Actual sources are immutable.
 """
 from wechat_ops import _png_rows
 import msg_geom
 source=safe(c['source_full'])
 if filehash(source)!=c['full_sha256']:raise ValueError('inventory_gap_source_changed')
 if gap not in c['gaps']:raise ValueError('inventory_gap_owner')
 left,top,right,bottom=gap['box'];width,height,channels,rows=_png_rows(str(source))
 if(width,height)!=(1080,2400)or channels not in(3,4)or not(140<=left<right<=940 and 230<=top<bottom<=c.get('viewport_bottom',2200)):raise ValueError('inventory_gap_geometry')
 for y in range(top,bottom):
  for x in range(left,right):
   offset=x*channels
   if tuple(rows[y][offset:offset+3])!=msg_geom.BG or channels==4 and rows[y][offset+3]!=255:return False
 return True

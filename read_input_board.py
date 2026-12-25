"""Requested physical regions on one fixed-size board; no OCR/model/network.

Original capture/request files stay immutable. This board is an actual model
input with its own receipt, never evidence that the extracted text is correct.
"""
from pathlib import Path
import hashlib,json,math,os,struct,zlib,binascii
from functools import lru_cache as _png_decode_lru
VERSION='requested_parent_board_v2_native'
WIDTH=1080;HEIGHT=2400;GUTTER=128;LABEL_SCALE=6
FONT={'0': ['01110', '10001', '10011', '10101', '11001', '10001', '01110'], '1': ['00100', '01100', '00100', '00100', '00100', '00100', '01110'], '2': ['01110', '10001', '00001', '00010', '00100', '01000', '11111'], '3': ['11110', '00001', '00001', '01110', '00001', '00001', '11110'], '4': ['00010', '00110', '01010', '10010', '11111', '00010', '00010'], '5': ['11111', '10000', '10000', '11110', '00001', '00001', '11110'], '6': ['01110', '10000', '10000', '11110', '10001', '10001', '01110'], '7': ['11111', '00001', '00010', '00100', '01000', '01000', '01000'], '8': ['01110', '10001', '10001', '01110', '10001', '10001', '01110'], '9': ['01110', '10001', '10001', '01111', '00001', '00001', '01110'], 'B': ['11110', '10001', '10001', '11110', '10001', '10001', '11110'], 'N': ['10001', '11001', '11001', '10101', '10011', '10011', '10001'], 'Q': ['01110', '10001', '10001', '10001', '10101', '10010', '01101'], 'G': ['01111', '10000', '10000', '10111', '10001', '10001', '01110']}
def sha(raw):return hashlib.sha256(raw).hexdigest()
def private(p):
 p=Path(p)
 if not p.is_absolute()or any(q.is_symlink()for q in(p,*p.parents))or not p.is_file():raise ValueError('board_unsafe_file')
 return p

def _canonical(v):return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def _chunk(k,b):return struct.pack('>I',len(b))+k+b+struct.pack('>I',binascii.crc32(k+b)&0xffffffff)
def _png(rows):
 raw=b''.join(b'\x00'+bytes(r)for r in rows)
 return b'\x89PNG\r\n\x1a\n'+_chunk(b'IHDR',struct.pack('>IIBBBBB',WIDTH,len(rows),8,2,0,0,0))+_chunk(b'IDAT',zlib.compress(raw))+_chunk(b'IEND',b'')
def _read(path):return json.loads(private(path).read_text())
def _map(path,root,remote):
 p=Path(path);root=Path(root);remote=Path(remote)
 if not p.is_absolute()or '..'in p.parts or not root.is_absolute()or not remote.is_absolute():raise ValueError('board_source_scope')
 try:rel=p.relative_to(remote)
 except ValueError:raise ValueError('board_source_scope')from None
 return private(root/rel)
def _full_box(b):
 if not isinstance(b,list)or len(b)!=4 or any(type(x)is not int for x in b):raise ValueError('board_box_shape')
 x0,y0,x1,y1=b
 if not(0<=x0<x1<=1080 and 0<=y0<y1<=2400):raise ValueError('board_box_bounds')
 return b

def _png_rows(path):
    # Read current bytes on every call: path/mtime never substitute for content.
    with open(path, "rb") as source:
        data = source.read()
    w, h, bpp, rows = _decode_png_rows_bytes(data)
    # Existing callers may change the container; cached rows stay immutable.
    return w, h, bpp, list(rows)

@_png_decode_lru(maxsize=8)
def _decode_png_rows_bytes(data):
    import zlib, struct
    pos = 8; idat = b""; w = h = 0; ct = 6
    while pos < len(data):
        ln = struct.unpack(">I", data[pos:pos + 4])[0]; typ = data[pos + 4:pos + 8]; body = data[pos + 8:pos + 8 + ln]
        if typ == b"IHDR": w, h, bd, ct = struct.unpack(">IIBB", body[:10])
        elif typ == b"IDAT": idat += body
        pos += 12 + ln
    bpp = 4 if ct == 6 else 3; raw = zlib.decompress(idat); stride = w * bpp; rows = []; prev = bytearray(stride); i = 0
    for _ in range(h):
        f = raw[i]; line = bytearray(raw[i + 1:i + 1 + stride]); i += 1 + stride
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0; b = prev[x]; c = prev[x - bpp] if x >= bpp else 0
            if f == 1: line[x] = (line[x] + a) & 255
            elif f == 2: line[x] = (line[x] + b) & 255
            elif f == 3: line[x] = (line[x] + (a + b) // 2) & 255
            elif f == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(bytes(line)); prev = line
    return w, h, bpp, tuple(rows)

@_png_decode_lru(maxsize=8)
def _rgb_rows_bytes(data):
 # Pure immutable content only. render rereads and checks the full current
 # bytes before this lookup; no path/mtime/authority result is cached.
 w,h,b,rows=_decode_png_rows_bytes(data)
 if(w,h)!=(WIDTH,HEIGHT)or b not in(3,4):raise ValueError('board_capture_dimensions')
 if b==4:
  if any(a!=255 for row in rows for a in row[3::4]):raise ValueError('board_alpha')
  rows=tuple(bytes(v for i,v in enumerate(row)if i%4!=3)for row in rows)
 return rows

def partition_center_gaps(gaps,data):
 """Partition original owned G rectangles at wholly blank native rows.
 No OCR, date/type inference or text equivalence. All RGB pixels and all blank
 padding remain in one exactly covering child; close multiline rows stay one.
 """
 rows=_rgb_rows_bytes(data);used={g['id']for g in gaps};next_id=max([int(x[1:])for x in used],default=-1)+1
 result=[];partitions=[]
 for gap in gaps:
  left,top,right,bottom=_full_box(gap['box']);ink_rows=[];count=0
  for y in range(top,bottom):
   row=rows[y][left*3:right*3];n=sum(row[x:x+3]!=b'\xed\xed\xed'for x in range(0,len(row),3))
   if n:ink_rows.append(y);count+=n
  groups=[]
  for y in ink_rows:
   if not groups or y-groups[-1][-1]-1>=32:groups.append([y])
   else:groups[-1].append(y)
  if len(groups)<=1:result.append(dict(gap));continue
  cuts=[top]+[(a[-1]+1+b[0])//2 for a,b in zip(groups,groups[1:])]+[bottom];children=[]
  for i,group in enumerate(groups):
   ident=gap['id']if i==0 else f'G{next_id:02d}'
   if i:
    if next_id>99:raise ValueError('board_gap_component_id_overflow')
    next_id+=1
   child={'id':ident,'before':gap['before'],'box':[left,cuts[i],right,cuts[i+1]],'parent_gap_id':gap['id'],'component_index':i}
   result.append(child);children.append(child)
  partitions.append({'parent_gap':dict(gap),'children':children,'complete_blank_row_minimum':32,
   'line_groups':[[g[0],g[-1]+1]for g in groups],'foreground_pixels':count,
   'entire_parent_rgb_sha256':sha(b''.join(row[left*3:right*3]for row in rows[top:bottom])),
   'whole_parent_covered_once':True,'type_or_date_inferred':False})
 return result,partitions

def top_gap_fragment(c,gap,identities,data):
 """Physical unread top fragment only; no date, type, or text inference."""
 if sha(data)!=c['full_sha256']:raise ValueError('board_top_gap_capture_changed')
 slots=c.get('slots',[])
 if not slots or gap not in c.get('gaps',[])or gap!=c['gaps'][0]or gap['before']!=slots[0]['id']:return None
 left,top,right,bottom=gap['box'];viewport_top=c.get('viewport_top',230)
 if top!=viewport_top or not(140<=left<right<=940 and 230==top<bottom<=c.get('viewport_bottom',2200)):return None
 slot=slots[0]
 coverage=slot.get('component_coverage',{});q=slot.get('quote')
 if not(coverage.get('body')=='complete'and not slot.get('body_cut')
  and coverage.get('nickname')in('visible_region','not_required')
  and(slot.get('side')=='right'or slot.get('nickname')and slot.get('nickname_signature')and(slot.get('nickname_component')or{}).get('complete'))
  and not(q or{}).get('cut')
  and(not slot.get('quote_unknown')or slot['id']==c.get('fully_visible_end_noquote_slot'))):return None
 if not identities.get(slot['id']):return None
 rows=_rgb_rows_bytes(data);ink=[]
 for y in range(top,bottom):
  for x in range(left,right):
   rgb=tuple(rows[y][x*3:x*3+3])
   if rgb!=(237,237,237):ink.append((x,y))
 if not ink:return None
 box=[min(x for x,y in ink),min(y for x,y in ink),max(x for x,y in ink)+1,max(y for x,y in ink)+1]
 if box[1]!=top or box[0]<=left or box[2]>=right or box[3]>=bottom:return None
 pixels=b''.join(row[left*3:right*3]for row in rows[top:bottom])
 return {'policy':'unread_top_gap_v1','source_full':c['source_full'],'full_sha256':c['full_sha256'],
  'screen':c['screen'],'gap_id':gap['id'],'gap_box':gap['box'],'fragment_box':box,
  'visible_gap_rgb_sha256':sha(pixels),'nonbackground_pixels':len(ink),
  'following_parent_id':identities[slot['id']],'preceding_parent_id':None,
  'text_and_type_unread':True,'date_inferred':False}

def render(manifest_path,request_path,source_root,remote_root):
 """Recompute every receipt field from current original files, no writes."""
 mp=private(manifest_path);rp=private(request_path);c=_read(mp);r=_read(rp)
 if r.get('manifest_sha256')!=sha(mp.read_bytes())or _map(r.get('manifest_path',''),source_root,remote_root)!=mp:raise ValueError('board_manifest_binding')
 if r.get('screen')!=c.get('screen')or Path(r.get('job_root',''))!=Path(remote_root):raise ValueError('board_job_binding')
 if c.get('version')!='physical_inventory_id'or r.get('policy')!='complete_parent_once_v1':raise ValueError('board_source_version')
 if c.get('model_input_policy')!=r.get('model_input_policy'):raise ValueError('board_input_policy_downgrade')
 sp=_map(c['source_small'],source_root,remote_root);fp=_map(c['source_full'],source_root,remote_root)
 full_data=fp.read_bytes()
 if sha(sp.read_bytes())!=c['small_sha256']or sha(full_data)!=c['full_sha256']:raise ValueError('board_capture_changed')
 rows=_rgb_rows_bytes(full_data)
 if c.get('gap_partition_policy')!=r.get('gap_partition_policy'):raise ValueError('board_gap_partition_policy_changed')
 if c.get('gap_partition_policy'):
  if c['gap_partition_policy']!='ordered_center_components_v1':raise ValueError('board_gap_partition_policy')
  expected_gaps,expected_partitions=partition_center_gaps(c['parent_gaps'],full_data)
  if c['gaps']!=expected_gaps or c.get('gap_partitions')!=expected_partitions:raise ValueError('board_gap_component_coverage_changed')
 slots=c['slots'];ids=[x['id']for x in slots];partition=[r.get(k)for k in('requested','reused','deferred')]
 if any(not isinstance(x,list)or len(set(x))!=len(x)for x in partition):raise ValueError('board_partition')
 if sum(map(len,partition))!=len(ids)or set().union(*map(set,partition))!=set(ids):raise ValueError('board_partition')
 requested=r['requested'];gids=r.get('requested_gaps');allg=[g['id']for g in c['gaps']]
 if not isinstance(gids,list)or len(gids)!=len(set(gids))or not set(gids)<=set(allg):raise ValueError('board_gap_partition')
 if requested!=[s for s in ids if s in set(requested)]or gids!=[g for g in allg if g in set(gids)]:raise ValueError('board_order')
 gparts=[r.get(k,[])for k in('requested_gaps','reused_gaps','edge_gaps','deferred_top_gaps')]
 if any(type(x)is not list for x in gparts)or sorted(sum(gparts,[]))!=sorted(allg)or len(set(sum(gparts,[])))!=len(allg):raise ValueError('board_gap_full_partition')
 if set(r.get('reused_gap_sources',{}))!=set(r.get('reused_gaps',[]))or set(r.get('reused_gap_proofs',{}))!=set(r.get('reused_gaps',[])):raise ValueError('board_gap_reuse_bindings')
 if set(r.get('bottom_name_obligations',{}))!=set(r.get('edge_gaps',[])):raise ValueError('board_gap_edge_bindings')
 if set(r.get('top_gap_obligations',{}))!=set(r.get('deferred_top_gaps',[])):raise ValueError('board_top_gap_bindings')
 for gid,obligation in r.get('top_gap_obligations',{}).items():
  gap=next((g for g in c['gaps']if g['id']==gid),None)
  if gap is None or top_gap_fragment(c,gap,r['parent_ids'],full_data)!=obligation:raise ValueError('board_top_gap_proof_changed')
 parts=[]
 def add(pid,kind,ident,box):parts.append({'parent_id':pid,'kind':kind,'id':ident,'source_full_box':_full_box(box)[:]})
 for slot in slots+[{'id':'END'}]:
  for g in c['gaps']:
   if g['before']==slot['id']and g['id']in gids:add(None,'gap',g['id'],g['box'])
  if slot['id']not in requested:continue
  if slot.get('body_cut')or slot.get('body_unobserved'):raise ValueError('board_incomplete_parent')
  pid=slot['id'];n=slot.get('nickname');q=slot.get('quote')
  if slot['side']=='left':
   nc=slot.get('nickname_component',{});gb=nc.get('glyph_box')
   if not n or nc.get('complete')is not True or not gb:raise ValueError('board_incomplete_nickname')
   nb=_full_box(n['box']);gb=_full_box(gb)
   if not(nb[0]<gb[0]<gb[2]<nb[2]and nb[1]<=gb[1]<gb[3]<=nb[3]):raise ValueError('board_nickname_owner')
   add(pid,'nickname',n['id'],[max(nb[0],gb[0]-2),max(nb[1],gb[1]-2),min(nb[2],gb[2]+2),min(nb[3],gb[3]+2)])
  elif slot['side']!='right'or n:raise ValueError('board_parent_side')
  add(pid,'body',pid,slot['body_box'])
  if q:
   if q.get('cut')is not False:raise ValueError('board_incomplete_quote')
   add(pid,'quote',q['id'],q['box'])
  elif slot.get('quote_unknown')and c.get('fully_visible_end_noquote_slot')!=pid:raise ValueError('board_quote_unknown')
 canvas=[bytearray(b'\xff\xff\xff'*WIDTH)for _ in range(HEIGHT)];y=8;proof=[]
 for item in parts:
  box=item['source_full_box'];small=[box[0]//2,box[1]//2,(box[2]+1)//2,(box[3]+1)//2];x0,y0,x1,y1=box;cw=x1-x0;ch=y1-y0;block=max(ch,7*LABEL_SCALE)
  if cw>WIDTH-GUTTER or y+block+6>HEIGHT:raise ValueError('board_fixed_canvas_overflow')
  crop=[row[x0*3:x1*3]for row in rows[y0:y1]]
  for dy,line in enumerate(crop):canvas[y+dy][GUTTER*3:(GUTTER+cw)*3]=line
  lx=4
  for char in item['id']:
   if char not in FONT:raise ValueError('board_invalid_id')
   glyph=FONT[char]
   for dy,line in enumerate(glyph):
    for dx,v in enumerate(line):
     if v=='1':
      for yy in range(LABEL_SCALE):
       for xx in range(LABEL_SCALE):
        pos=(lx+dx*LABEL_SCALE+xx)*3;canvas[y+dy*LABEL_SCALE+yy][pos:pos+3]=b'\x00\x32\x82'
   lx+=(len(glyph[0])+1)*LABEL_SCALE
  if lx>GUTTER:raise ValueError('board_label_overflow')
  proof.append({**item,'source_small_box':small,'board_box':[GUTTER,y,GUTTER+cw,y+ch],'label_box':[4,y,lx,y+7*LABEL_SCALE],'pixel_sha256':sha(b''.join(crop))});y+=block+6
 image=_png(canvas[:y])
 receipt={'version':VERSION,'manifest_path':str(mp),'manifest_sha256':sha(mp.read_bytes()),'request_path':str(rp),'request_sha256':sha(rp.read_bytes()),'source_root':str(Path(source_root)),'remote_root':str(Path(remote_root)),'source_small_path':str(sp),'source_small_sha256':c['small_sha256'],'source_full_path':str(fp),'source_full_sha256':c['full_sha256'],'screen':c['screen'],'requested':requested,'requested_gaps':gids,'reused':r['reused'],'deferred':r['deferred'],'reused_gaps':r.get('reused_gaps',[]),'dimensions':[WIDTH,y],'max_dimensions':[WIDTH,HEIGHT],'native_pixel_source':'source_full','image_count':1,'input_sha256':sha(image),'used_height':y,'regions':proof,'source_pixels_unchanged':True,'source_crop_scale':1,'body_text_verified':False,'supersedes_capture_model_image':True}
 if c.get('gap_partition_policy'):receipt.update(gap_partition_policy=c['gap_partition_policy'],parent_gaps=c['parent_gaps'],gap_partitions=c['gap_partitions'])
 if 'deferred_top_gaps'in r:receipt.update(deferred_top_gaps=r['deferred_top_gaps'],top_gap_obligations=r['top_gap_obligations'])
 return image,receipt

def create(manifest_path,request_path,source_root,remote_root,output_dir):
 image,receipt=render(manifest_path,request_path,source_root,remote_root);folder=Path(output_dir)
 if not folder.is_absolute()or not folder.is_dir()or any(p.is_symlink()for p in(folder,*folder.parents)):raise ValueError('board_output_scope')
 ip=folder/f"screen{receipt['screen']}_requested_board.png";rp=folder/f"screen{receipt['screen']}_requested_board.json"
 receipt['input_path']=str(ip)
 for p,raw in [(ip,image),(rp,(_canonical(receipt)+'\n').encode())]:
  fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
  with os.fdopen(fd,'wb')as f:f.write(raw);f.flush();os.fsync(f.fileno())
 return {'input_path':str(ip),'input_sha256':sha(image),'receipt_path':str(rp),'receipt_sha256':sha(rp.read_bytes())}

def _expected(receipt,expected):
 if expected is None:return
 pairs={'manifest_path':'manifest_path','manifest_sha256':'manifest_sha256','request_path':'parent_request_path','request_sha256':'parent_request_sha256'}
 if any(receipt.get(a)!=expected.get(b)for a,b in pairs.items()):raise ValueError('board_expected_request_mismatch')
 if 'screen'in expected and receipt['screen']!=expected['screen']:raise ValueError('board_expected_screen_mismatch')

def validate(binding,expected=None):
 if set(binding)!={'input_path','input_sha256','receipt_path','receipt_sha256'}:raise ValueError('board_binding_shape')
 receipt_path=private(binding['receipt_path']);receipt=_read(receipt_path)
 if sha(receipt_path.read_bytes())!=binding['receipt_sha256']:raise ValueError('board_receipt_changed')
 _expected(receipt,expected)
 image,want=render(receipt['manifest_path'],receipt['request_path'],receipt['source_root'],receipt['remote_root']);want['input_path']=receipt['input_path']
 if receipt!=want or binding['input_path']!=want['input_path']or binding['input_sha256']!=want['input_sha256']:raise ValueError('board_receipt_mismatch')
 if private(binding['input_path']).read_bytes()!=image:raise ValueError('board_input_changed')
 return receipt

def validate_copied(binding,copied_source_root,remote_job_root,expected):
 """Verify an unchanged remote receipt against a scoped local source copy.

 All remote path strings and original hashes remain unchanged. Only file lookup
 is mapped; paths outside this exact remote job are rejected, never rewritten.
 """
 if set(binding)!={'input_path','input_sha256','receipt_path','receipt_sha256'}:raise ValueError('board_binding_shape')
 remote=Path(remote_job_root);root=Path(copied_source_root)
 rp=_map(binding['receipt_path'],root,remote);receipt=_read(rp)
 if sha(rp.read_bytes())!=binding['receipt_sha256']:raise ValueError('board_receipt_changed')
 if receipt['source_root']!=str(remote)or receipt['remote_root']!=str(remote):raise ValueError('board_copied_job_scope')
 _expected(receipt,expected)
 expected_folder=remote/'evidence/read_input_boards'
 if Path(binding['receipt_path']).parent!=expected_folder or Path(binding['input_path']).parent!=expected_folder:raise ValueError('board_copied_input_scope')
 mp=_map(receipt['manifest_path'],root,remote);request=_map(receipt['request_path'],root,remote)
 image,want=render(mp,request,root,remote)
 for k in('manifest_path','request_path','source_small_path','source_full_path'):
  # Every original string is separately confined and points to the exact file
  # already used by render. Merely supplying a plausible remote string is not enough.
  if _map(receipt[k],root,remote)!=Path(want[k]):raise ValueError('board_copied_path_binding')
  want[k]=receipt[k]
 want['source_root']=str(remote);want['input_path']=binding['input_path']
 if receipt!=want or binding['input_sha256']!=want['input_sha256']:raise ValueError('board_receipt_mismatch')
 if _map(binding['input_path'],root,remote).read_bytes()!=image:raise ValueError('board_input_changed')
 return receipt

def _strict_array(raw):
 def unique(pairs):
  out={}
  for k,v in pairs:
   if k in out:raise ValueError('board_raw_duplicate_key')
   out[k]=v
  return out
 def bad_constant(value):raise ValueError('board_raw_nonjson')
 value=json.loads(raw,object_pairs_hook=unique,parse_constant=bad_constant)
 if not isinstance(value,list)or any(not isinstance(x,dict)for x in value):raise ValueError('board_raw_not_array')
 return value

def verify_actual_input(binding,diagnostic,expected,obj,*,copied_source_root=None,remote_job_root=None):
 """Bind immutable raw-call diagnostics to this requested-only actual input."""
 if copied_source_root is None:receipt=validate(binding,expected)
 else:receipt=validate_copied(binding,copied_source_root,remote_job_root,expected)
 if diagnostic=={'no_model_empty_request':True}:
  if obj!=[]or receipt['requested']or receipt['requested_gaps']:raise ValueError('board_nonempty_request_without_model')
  return receipt
 if copied_source_root is None:dp=private(diagnostic['path'])
 else:dp=_map(diagnostic['path'],copied_source_root,remote_job_root)
 if set(diagnostic)!={'path','sha256'}or sha(dp.read_bytes())!=diagnostic['sha256']:raise ValueError('board_diagnostic_changed')
 d=_read(dp)
 if (d.get('actual_input_binding')!=binding or d.get('source_sha256')!=binding['input_sha256']
     or d.get('source_image')!=Path(binding['input_path']).name or d.get('screen')!=receipt['screen']
     or d.get('parsed_array')!=obj or _strict_array(d.get('raw'))!=obj or d.get('parse_status')!='complete_message_array'
     or d.get('output_schema')!='physical_inventory_id' or d.get('no_think_requested')is not True
     or d.get('finish_reason')=='length' or d.get('error_type')is not None):raise ValueError('board_actual_call_mismatch')
 # Call evidence must be in the same original job evidence directory.
 origin=Path(remote_job_root if copied_source_root is not None else receipt['source_root'])
 if Path(diagnostic['path']).parent!=origin/'evidence/read_extract_attempts':raise ValueError('board_diagnostic_scope')
 return receipt

def prompt(receipt):
 template=[]
 for region in receipt['regions']:
  if region['kind']=='body':
   bid=region['id'];n=next((x['id']for x in receipt['regions']if x['parent_id']==bid and x['kind']=='nickname'),'');q=next((x['id']for x in receipt['regions']if x['parent_id']==bid and x['kind']=='quote'),'')
   template.append({'type':'text','bubble_id':bid,'nickname_id':n,'name':('逐字读取'+n if n else''),'name_state':'readable'if n else'none','text':'逐字读取'+bid,'quote_id':q,'quote':('逐字读取'+q if q else''),'quote_state':'full'if q else'none','uncertain':False,'uncertain_parts':[]})
  elif region['kind']=='gap':template.append({'type':'time','gap_id':region['id'],'text':'逐字读取'+region['id']})
 return '''最终必须只输出一个完整JSON数组，禁止Markdown代码围栏、禁止【B02】等标题，禁止每条消息分别输出数组。第一字符必须是[，最后字符必须是]，所有对象之间使用逗号。
附图不是整屏聊天，而是从同一原始截图逐像素裁出的本次待读组件板。左侧蓝色B/N/Q/G是技术标签，不属于聊天文字。每个标签右侧只有它自己那一块原图，按标签读取，禁止从别的标签借文字。N是紧随其后的直属B的昵称；Q是前面B的直属引用；没有N的B是右侧我方。每个列出B恰好输出一次并保持顺序。每个G是一个按完整空白行独立划分的中心消息块；独立日期时间行必须用time，system不得包含别的G日期，分享历史分隔、邀请/加入群聊通知及参与人文字用system，只有真正纯背景才用other gap_state=empty。每个G按板上顺序输出一次，绝不能把日期和系统通知合并，也不能把通知或分享分隔当空白；保留系统块的全部行、昵称、人数及符号。G文字不可借给B。图片/回单消息的type必须为image、text留空；保留原图供另行核验，不在此读取图片内金额或其他业务事实，昵称仍只来自直属N。真正普通聊天文字气泡不得标成image。文件及语音仍按实际type及原可见内容处理。看不清保留?并uncertain=true，数量、日期、否定词不得猜。正文元素必须含全部字段：{"type":"text|voice|image|file|other","bubble_id":"B编号","nickname_id":"直属N编号或空","name":"直属N原文或空","name_state":"readable|unreadable|clipped|none","text":"直属B原文","quote_id":"直属Q编号或空","quote":"直属Q原文或空","quote_state":"full|unreadable|none","uncertain":false,"uncertain_parts":[]}。没有N或Q的字段使用空字符串及none；看不清使用unreadable和uncertain=true。G元素用{"type":"time|system","gap_id":"G编号","text":"原样文字"}；真正空白用{"type":"other","gap_id":"G编号","gap_state":"empty","text":"","uncertain":false,"uncertain_parts":[]}。本板只包含几何上完整可见的Q引用区域，没有被图像边缘裁断的Q。quote_state只允许full、unreadable、none：有Q且可见文字全部读清就填full；真正看不清填unreadable并uncertain=true；没有Q才填none。微信引用摘要末尾自带的...或…是界面省略符，不是图片裁断。即使Q末尾有省略号，可见摘要已全部读清仍填full，并逐字保留原省略号；full不代表被引用原消息全文，不得补写任何隐藏原文。只输出一个完整JSON数组；不输出坐标，不输出未列出ID。\n本次B及直属组件：'''+json.dumps([{'id':x['id'],'parent_id':x['parent_id'],'kind':x['kind']}for x in receipt['regions']],ensure_ascii=False,separators=(',',':'))+'\nrequested B='+json.dumps(receipt['requested'])+'; requested G='+json.dumps(receipt['requested_gaps'])+'\n唯一数组的ID顺序必须为：'+json.dumps([x['id']for x in receipt['regions']if x['kind']in('body','gap')])+'\n下面是唯一数组封装模板：'+json.dumps(template,ensure_ascii=False,separators=(',',':'))+'\n模板中的逐字读取是待填内容，不能作为答案；type及不确定字段按实际图像填写，G空白按上面other结构。保留全部ID且只输出这一个数组，不要标题或代码围栏。'

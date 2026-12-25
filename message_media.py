"""Private media-only acquisition. Called ONLY by the existing serial worker.
Never import this module into public documentation. No deletion is performed.
"""
import datetime, hashlib, json, mimetypes, os, re, shlex, subprocess, time
from pathlib import Path
import struct_read as S
import wechat_ops as W
import media_similarity as V

ERRORS={
 "MEDIA_FORBIDDEN":(403,"access to the source task is not permitted"),
 "JOB_NOT_FOUND":(404,"source task not found"),
 "MEDIA_WRONG_INDEX":(404,"message index is not present"),
 "MEDIA_WRONG_CONVERSATION":(409,"conversation does not match the source task"),
 "MEDIA_JOB_NOT_READY":(409,"source must be a successful reading task"),
 "MEDIA_UNSUPPORTED_TYPE":(415,"only image and file messages are supported"),
 "MEDIA_NOT_REQUESTED":(404,"request this attachment before polling"),
 "MEDIA_NOT_RETAINED":(404,"a full-size original is not retained or could not be obtained"),
 "MEDIA_EXPIRED":(410,"the original or its retained copy has expired"),
 "MEDIA_NOT_UNIQUELY_LOCATED":(409,"the message could not be uniquely located"),
 "MEDIA_REFERENCE_CHANGED":(409,"the recorded source reference has changed"),
 "MEDIA_VERIFICATION_FAILED":(409,"attachment did not pass identity or content checks"),
 "MEDIA_INTEGRITY_FAILED":(409,"retained bytes failed their size or digest check"),
 "MEDIA_EXPORT_CONFLICT":(409,"an existing item would conflict with this acquisition"),
 "MEDIA_SIZE_MISMATCH":(409,"file size does not agree with the message"),
 "MEDIA_EXPORT_FAILED":(409,"exactly one new attachment could not be confirmed"),
 "MEDIA_LOCATOR_UNAVAILABLE":(409,"the source lacks sufficient retained locating evidence"),
 "MEDIA_INTERRUPTED":(409,"acquisition was interrupted and was not repeated"),
 "MEDIA_CANCELLED":(409,"acquisition was cancelled"),
 "MEDIA_BACKEND_FAILED":(503,"attachment acquisition is temporarily unavailable"),
}
class MediaError(W.OpsError):
 def __init__(self,code,detail=""):
  self.http=ERRORS[code][0]
  super().__init__(code,"media",ERRORS[code][1]+(": "+detail if detail else ""))

def fingerprint(m):
 return hashlib.sha256(json.dumps(m,ensure_ascii=False,sort_keys=True,separators=(",",":"),default=str).encode()).hexdigest()

def validate(source,jid,index,conversation):
 if source is None:raise MediaError("JOB_NOT_FOUND")
 if source.get("id")!=jid:raise MediaError("MEDIA_REFERENCE_CHANGED")
 if source.get("type")!="read_messages" or source.get("status")!="succeeded":raise MediaError("MEDIA_JOB_NOT_READY")
 r=source.get("result") or {}
 if conversation!=r.get("conversation",(source.get("params") or {}).get("conversation")):raise MediaError("MEDIA_WRONG_CONVERSATION")
 msgs=r.get("messages") or []
 if type(index) is not int or not 0<=index<len(msgs):raise MediaError("MEDIA_WRONG_INDEX")
 m=msgs[index]
 if m.get("type") not in ("image","file"):raise MediaError("MEDIA_UNSUPPORTED_TYPE")
 return {"job_id":jid,"message_index":index,"conversation":conversation},m,fingerprint(m)

def _capture_date(source):
 try:return datetime.datetime.fromtimestamp(source["_created_ts"])
 except (KeyError,ValueError,TypeError):
  try:return datetime.datetime.strptime(source["created_at"][:19],"%Y-%m-%d %H:%M:%S")
  except Exception:raise MediaError("MEDIA_LOCATOR_UNAVAILABLE")

def _identity(r,when):
 return (r.get("kind"),r.get("side"),r.get("name") or r.get("avatar"),r.get("text"),r.get("quote"),r.get("file"),r.get("file_size"),S.absolute_time(r.get("time"),when) if r.get("time") else None)

def template(base,source,index):
 m=source["result"]["messages"][index];e=m.get("_evidence") or {}
 if any(m.get(k) for k in ("uncertain","sender_unknown","uncertain_parts","conflict_variants","date_conflict","quote_conflict")) or e.get("includes_quote"):raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")
 jid=source["id"]
 if not re.fullmatch(r"[a-zA-Z0-9_-]+",jid):raise MediaError("MEDIA_LOCATOR_UNAVAILABLE")
 folder=Path(base)/"jobs"/jid
 try:
  evidence=(folder/e["file"]).resolve()
  if folder.resolve() not in evidence.parents or not evidence.is_file():raise ValueError("evidence missing")
  p=folder/"struct"/f"s_scr{int(e['view'])}.xml"
  page=S.chat_page(S.parse_xml(p.read_text()))
  hits=[i for i,r in enumerate(page["items"]) if r.get("box") and abs(r["box"][0]-e["x"]-6)<=1 and abs(r["box"][1]-e["y"]-6)<=1 and r["kind"]==m["type"] and S.complete(r)]
 except Exception:raise MediaError("MEDIA_LOCATOR_UNAVAILABLE")
 if len(hits)!=1:raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")
 i=hits[0];items=page["items"];lo=max(0,i-1);hi=min(len(items),i+2)
 context=items[lo:hi]
 if len(context)<3 or not all(S.complete(r) for r in context) or not any((r["kind"]=="text" and len(r.get("text") or "")>=4) or (r["kind"]=="file" and len(r.get("file") or "")>=4) for r in context):raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")
 rec=items[i];sender=rec.get("name") or rec.get("avatar")
 if not sender:raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")
 if m.get("sender") not in (sender,"me",""):raise MediaError("MEDIA_REFERENCE_CHANGED")
 if m.get("sender") in ("me","") and rec.get("side")!="right":raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")
 if m["type"]=="file" and (m.get("text")!=rec.get("file") or (m.get("file_size") and m["file_size"]!=rec.get("file_size"))):raise MediaError("MEDIA_REFERENCE_CHANGED")
 when=_capture_date(source)
 time_target=S.absolute_time(m.get("time_section"),when)
 if not time_target:raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")
 governing=next((r.get("time") for r in reversed(context[:i-lo+1]) if r.get("time")),None)
 if not governing or S.absolute_time(governing,when)!=time_target:raise MediaError("MEDIA_LOCATOR_UNAVAILABLE")
 return {"context":[_identity(r,when) for r in context],"relative_index":i-lo,"record":rec,"evidence":str(evidence),"date":time_target,"source_when":when,"message":m}

def matches(page,t):
 ids=[_identity(r,datetime.datetime.now()) for r in page["items"]];want=t["context"];n=len(want);hits=[]
 for start in range(len(ids)-n+1):
  if ids[start:start+n]==want and all(S.complete(r) for r in page["items"][start:start+n]):hits.append(start+t["relative_index"])
 return hits

def _crop(ops,page,index,name):
 full,_=ops.screenshot(name+"_frame.png");r=page["items"][index];box=S._box_dict(r["box"])
 p=Path(ops.workdir)/(name+"_bubble.png")
 subprocess.run(["/usr/bin/sips","--cropToHeightWidth",str(box["height"]),str(box["width"]),"--cropOffset",str(box["y"]),str(box["x"]),full,"--out",str(p)],capture_output=True,check=True)
 return p

def header_sha(path):
 # Status-clock rows are excluded; the entire title text region is exact.
 w,h,bpp,rows=W._png_rows(str(path))
 if (w,h)!=(1080,2400) or bpp not in (3,4):raise MediaError("MEDIA_BACKEND_FAILED")
 return hashlib.sha256(str((w,h,bpp)).encode()+b"".join(r[140*bpp:930*bpp] for r in rows[110:220])).hexdigest()

def same_header(reference,current):
 a=header_sha(reference);b=header_sha(current)
 if a!=b:raise MediaError("MEDIA_WRONG_CONVERSATION")
 return a

def locate(ops,t,conversation,max_screens=100,budget=540):
 opened=ops.open_conversation(conversation) or {}
 state=opened.get("state") or {}
 if state.get("page")!="chat" or not W.title_matches(state.get("title"),conversation):raise MediaError("MEDIA_WRONG_CONVERSATION")
 title_reference,_=ops.screenshot("media_open_title.png")
 # The opener confirms the complete title. Prove its pixels never changed;
 # do not introduce a second, potentially inconsistent title recognition.
 S._page(ops,"m_open");pg=S._seek_newest(ops,"m_seek")
 if pg.get("pill"):raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")
 found={};off=0;start=time.monotonic();coverage=False;scanned=0
 for n in range(max_screens):
  scanned=n+1
  ops.log(f"media locate scan={n} unique_candidates={len(found)}")
  for i in matches(pg,t):
   pos=pg["items"][i]["b"][1]+off
   found[next((p for p in found if abs(p-pos)<=4),pos)]=True
  older=[S.absolute_time(r.get("time")) for r in pg["items"] if r.get("time") and S.complete(r)]
  if found and any(d and d<t["date"] for d in older):coverage=True;break
  if time.monotonic()-start>budget:break
  S._swipe(540,856,540,1556,1400);time.sleep(.8)
  new,_=S._page(ops,f"m_scan{n}")
  if S.screen_key(new)==S.screen_key(pg):coverage=True;pg=new;break
  try:dy=S.align(pg,new)
  except S.Unavailable:raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")
  off-=dy;pg=new
 if not coverage or len(found)!=1:raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")
 # Return through already covered history, never select a coordinate remembered
 # from a stale screenshot. Identity is rechecked at the actual tap frame.
 for k in range(scanned+3):
  hits=matches(pg,t)
  if len(hits)>1:raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")
  if len(hits)==1:
   i=hits[0];current=_crop(ops,pg,i,"media_target")
   scores=V.compare(t["evidence"],current,trim_a=6,trim_b=6)
   if not V.accepted(scores,mode="thumbnail"):raise MediaError("MEDIA_VERIFICATION_FAILED")
   header=same_header(title_reference,Path(ops.workdir)/"media_target_frame.png")
   # A final structure read prevents a title-capture/UI-change race.
   fresh,_=S._page(ops,"media_before_tap")
   if S.screen_key(fresh)!=S.screen_key(pg):raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")
   return pg["items"][i],current,{"scanned":scanned,"thumbnail_scores":scores,"unique_candidates":1,"header_sha256":header,"verifier_version":V.VERSION}
  S._swipe(540,1556,540,856,1400);time.sleep(.8)
  pg,_=S._page(ops,f"m_return{k}")
 raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")

def _nodes(ops,tag):
 _,root=S.dump(ops.workdir,tag);return S.mm_nodes(root)

def _tap_named(ops,nodes,name,desc=False):
 hits=[n for n in nodes if (n.desc if desc else n.text)==name]
 if len(hits)!=1:raise MediaError("MEDIA_BACKEND_FAILED")
 ops.tap(hits[0].cx,hits[0].cy)

def confirm_image_copy(ops,nodes):
 # Re-saving a previously exported image opens a read-only duplicate-copy
 # confirmation. It must still create a NEW file; never reuse the old copy.
 prompt=any((n.text or "").startswith("已保存过图片到系统相册\n可在相册 ") and (n.text or "").endswith(" 处查看") for n in nodes)
 copies=[n for n in nodes if n.text=="再次保存"]
 if prompt:
  if len(copies)!=1:raise MediaError("MEDIA_EXPORT_FAILED")
  _tap_named(ops,nodes,"再次保存");return True
 if copies:raise MediaError("MEDIA_EXPORT_FAILED")
 return False

def _expired(nodes):
 return any(n.text in ("图片已过期或已被清理","文件已过期或已被清理","文件已过期","图片已过期") for n in nodes)

def listing(folder):
 if folder not in ("/sdcard/Pictures/WeiXin","/sdcard/Download/WeiXin"):raise ValueError("unsupported directory")
 cmd='for f in '+shlex.quote(folder)+'/*; do [ -f "$f" ] && stat -c "%n|%s|%Y" "$f"; done; date +%s'
 rc,out,err=S._sh(["shell",cmd]);lines=out.splitlines()
 if rc or not lines or not lines[-1].strip().isdigit():raise MediaError("MEDIA_BACKEND_FAILED")
 files={}
 for line in lines[:-1]:
  parts=line.rsplit("|",2)
  if len(parts)!=3 or not parts[0].startswith(folder+"/") or any(c in parts[0] for c in ("\n","\r","\0")):raise MediaError("MEDIA_BACKEND_FAILED")
  try:files[parts[0]]={"size":int(parts[1]),"mtime":int(parts[2])}
  except ValueError:raise MediaError("MEDIA_BACKEND_FAILED")
 return files,int(lines[-1])

def new_file(before,after,start_epoch,end_epoch):
 # Also reject overwrites of pre-existing entries, even if one new file exists.
 if any(before[p]!=after.get(p) for p in before):raise MediaError("MEDIA_EXPORT_CONFLICT")
 added=set(after)-set(before)
 if len(added)!=1:raise MediaError("MEDIA_EXPORT_FAILED")
 path=next(iter(added));meta=after[path]
 if meta["size"]<=0 or not start_epoch-2<=meta["mtime"]<=end_epoch+2:raise MediaError("MEDIA_EXPORT_FAILED")
 return path,meta

def size_matches(label,size):
 m=re.fullmatch(r"(\d+(?:\.\d+)?)\s*(B|KB|K|MB|M|GB|G)",label or "",re.I)
 if not m:return False
 value=float(m.group(1));unit=m.group(2).upper();factor={"B":1,"K":1024,"KB":1024,"M":1024**2,"MB":1024**2,"G":1024**3,"GB":1024**3}[unit]
 if factor==1:return size==value
 digits=len(m.group(1).split(".")[1]) if "." in m.group(1) else 0
 half=.5*(10**-digits)*factor
 return value*factor-half<=size<=value*factor+half

def resolve_filename(displayed,nodes):
 def safe(name):return isinstance(name,str) and name not in (".","..") and bool(name) and not any(c in name for c in ("/","\\","\n","\r","\0"))
 if not safe(displayed):raise MediaError("MEDIA_VERIFICATION_FAILED")
 tokens=re.split(r"(?:\.\.\.|…)",displayed)
 def agrees(full):
  if not safe(full):return False
  if full==displayed:return True
  if len(tokens)!=2 or min(map(len,tokens))<4 or "..." in full or "…" in full:return False
  return full.startswith(tokens[0]) and full.endswith(tokens[1]) and len(full)>len(tokens[0])+len(tokens[1])
 candidates=[n.text for n in nodes if agrees(n.text)]
 # If a full name is available, a stale abbreviated underlay cannot count as it.
 full=[name for name in candidates if name!=displayed]
 if len(tokens)>1 and not full:raise MediaError("MEDIA_VERIFICATION_FAILED")
 candidates=full if full else candidates
 if len(candidates)!=1:raise MediaError("MEDIA_VERIFICATION_FAILED")
 return candidates[0]

def restore_chat(ops):
 # Tree-based view dismissal, not title OCR: a photo overlay exposes the stale
 # underlying chat tree, so explicitly reject that overlay before declaring chat.
 for i in range(5):
  try:
   _,root=S.dump(ops.workdir,f"media_restore{i}")
   nodes=S.mm_nodes(root)
   overlay=any(n.desc=="图像" and n.x2-n.x1>=1000 and n.y2-n.y1>=1800 for n in nodes)
   pg=S.chat_page(root)
   if pg is not None and not overlay:
    S._sh(["shell","am broadcast -a ADB_CLEAR_TEXT"]);return True
  except S.Unavailable:pass
  ops.back()
 return False

def acquire(base,source,index,conversation,ops,expected_fingerprint):
 ref,m,fp=validate(source,source["id"],index,conversation)
 if fp!=expected_fingerprint:raise MediaError("MEDIA_REFERENCE_CHANGED")
 t=template(base,source,index)
 folder="/sdcard/Pictures/WeiXin" if m["type"]=="image" else "/sdcard/Download/WeiXin"
 try:
  rec,current,proof=locate(ops,t,conversation)
  before,begin=listing(folder)
  filename=rec.get("file")
  if m["type"]=="file":
   if not filename or filename in (".","..") or any(c in filename for c in ("/","\\","\n","\r","\0")):raise MediaError("MEDIA_VERIFICATION_FAILED")
   if folder+"/"+filename in before:raise MediaError("MEDIA_EXPORT_CONFLICT")
  b=rec["box"];ops.tap((b[0]+b[2])//2,(b[1]+b[3])//2);time.sleep(.8)
  nodes=_nodes(ops,"media_opened")
  if _expired(nodes):raise MediaError("MEDIA_EXPIRED")
  if m["type"]=="image":
   if not any(n.desc=="图像" and n.x2-n.x1>=1000 and n.y2-n.y1>=1800 for n in nodes):raise MediaError("MEDIA_BACKEND_FAILED")
   original=[n for n in nodes if re.match(r"^查看原图(?:[（( ].*)?$",n.text or "")]
   if len(original)>1:raise MediaError("MEDIA_VERIFICATION_FAILED")
   if original:
    ops.tap(original[0].cx,original[0].cy)
    for k in range(8):
     time.sleep(.5);nodes=_nodes(ops,f"media_original{k}")
     if _expired(nodes):raise MediaError("MEDIA_EXPIRED")
     if not any((n.text or "").startswith("查看原图") for n in nodes):break
    else:raise MediaError("MEDIA_NOT_RETAINED")
   S._sh(["shell","input swipe 540 1100 540 1100 850"]);time.sleep(.3)
   _tap_named(ops,_nodes(ops,"media_save_menu"),"保存图片")
   time.sleep(.4);confirm_image_copy(ops,_nodes(ops,"media_save_ack"))
  else:
   filename=resolve_filename(filename,nodes)
   if folder+"/"+filename in before:raise MediaError("MEDIA_EXPORT_CONFLICT")
   _tap_named(ops,nodes,"更多",desc=True);time.sleep(.3)
   _tap_named(ops,_nodes(ops,"media_file_menu"),"保存")
  # Do not pull any old file; do not select the newest pre-existing file.
  after={};end=begin
  for k in range(8):
   time.sleep(.4);after,end=listing(folder)
   if set(after)-set(before):break
  export_audit={"before":before,"after":after,"device_start_epoch":begin,"device_end_epoch":end,"new_file_count":len(set(after)-set(before))}
  (Path(ops.workdir)/"media-export.json").write_text(json.dumps(export_audit,ensure_ascii=False,indent=2)+"\n")
  path,meta=new_file(before,after,begin,end)
  if filename and Path(path).name!=filename:raise MediaError("MEDIA_VERIFICATION_FAILED")
  filename=filename or Path(path).name
  destdir=Path(ops.workdir)/"original";destdir.mkdir(exist_ok=True)
  dest=destdir/filename
  if dest.exists():raise MediaError("MEDIA_EXPORT_CONFLICT")
  rc,_,_=S._sh(["pull",path,str(dest)],timeout=90)
  if rc or not dest.is_file() or dest.stat().st_size!=meta["size"]:raise MediaError("MEDIA_INTEGRITY_FAILED")
  data=dest.read_bytes();sha=hashlib.sha256(data).hexdigest()
  rc,remote_hash,_=S._sh(["shell","sha256sum "+shlex.quote(path)])
  if rc or remote_hash.split()[0]!=sha:raise MediaError("MEDIA_INTEGRITY_FAILED")
  audit={"reference":ref,"source_fingerprint":fp,"location":proof,"new_file_count":1,"device_file":path,"file_stat":meta,"device_start_epoch":begin,"device_end_epoch":end,"local_sha256":sha,"remote_sha256":remote_hash.split()[0],"byte_size":len(data),"displayed_filename":rec.get("file"),"resolved_filename":filename}
  (Path(ops.workdir)/"media-acquisition.json").write_text(json.dumps(audit,ensure_ascii=False,indent=2)+"\n")
  mime=mimetypes.guess_type(filename)[0] or "application/octet-stream"
  dims=None
  if m["type"]=="image":
   if data.startswith(b"\xff\xd8\xff"):mime="image/jpeg"
   elif data.startswith(b"\x89PNG\r\n\x1a\n"):mime="image/png"
   else:raise MediaError("MEDIA_VERIFICATION_FAILED")
   dims=V.dimensions(dest);bw,bh=V.dimensions(current);bw-=12;bh-=12
   if dims[0]<=bw or dims[1]<=bh:raise MediaError("MEDIA_NOT_RETAINED")
   scores=V.compare(dest,t["evidence"],trim_b=6)
   if not V.accepted(scores):raise MediaError("MEDIA_VERIFICATION_FAILED")
   proof["content_scores"]=scores
  else:
   if not size_matches(rec.get("file_size"),len(data)):raise MediaError("MEDIA_SIZE_MISMATCH")
   if mime=="application/pdf" and not data.startswith(b"%PDF-"):raise MediaError("MEDIA_VERIFICATION_FAILED")
  endtime=time.time()
  result={"reference":ref,"filename":filename,"mime_type":mime,"byte_size":len(data),"sha256":sha,"original":True,
          "expires_at":datetime.datetime.fromtimestamp(endtime+30*86400,datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds"),
          "_path":str(dest),"_expires_ts":endtime+30*86400,"_fingerprint":fp,"_verification":proof,"_retained_device_copy":path}
  if dims:result["width"],result["height"]=dims
  (Path(ops.workdir)/"media-verification.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
  return result
 except MediaError:raise
 except S.Unavailable:raise MediaError("MEDIA_NOT_UNIQUELY_LOCATED")
 except Exception as e:raise MediaError("MEDIA_BACKEND_FAILED",type(e).__name__)
 finally:
  # Only navigation, never a send/share action; the worker additionally parks.
  try:restore_chat(ops)
  except Exception:pass

def public_result(result):
 if not isinstance(result,dict):return None
 out={k:result[k] for k in ("reference","filename","mime_type","byte_size","sha256","original","expires_at","width","height") if k in result}
 from urllib.parse import urlencode
 ref=out.get("reference") or {}
 if ref:out["download"]="/jobs/"+ref["job_id"]+"/messages/"+str(ref["message_index"])+"/media/content?"+urlencode({"conversation":ref["conversation"]})
 return out

def content(result,workdir):
 if not isinstance(result,dict) or not result.get("original"):raise MediaError("MEDIA_NOT_RETAINED")
 if time.time()>=result.get("_expires_ts",0):raise MediaError("MEDIA_EXPIRED")
 try:
  path=Path(result["_path"])
  root=Path(workdir).resolve()/"original"
  if path.is_symlink() or root not in path.resolve().parents:raise ValueError("outside original cache")
  b=path.read_bytes()
 except Exception:raise MediaError("MEDIA_INTEGRITY_FAILED")
 if len(b)!=result.get("byte_size") or hashlib.sha256(b).hexdigest()!=result.get("sha256"):raise MediaError("MEDIA_INTEGRITY_FAILED")
 return b


def result_violations(job):
 if job.get("status")!="succeeded":return []
 r=job.get("result") or {};v=[]
 if not r.get("original") or not isinstance(r.get("reference"),dict):v.append("media missing reference/original")
 if type(r.get("byte_size")) is not int or r.get("byte_size",0)<=0:v.append("invalid media byte size")
 if not re.fullmatch(r"[a-f0-9]{64}",str(r.get("sha256",""))):v.append("invalid media digest")
 if not r.get("filename") or not r.get("mime_type") or not r.get("expires_at"):v.append("incomplete media metadata")
 return v

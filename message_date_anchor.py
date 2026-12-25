"""Date-level, source-bound UI section provenance. No clock/model/network I/O."""
from copy import deepcopy
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
import hashlib,json,math,re
VERSION='physical_section_capture_date_v1'
# .11: absolute month-day dividers ("11月4日 15:04", "2025年12月30日 10:00"). The year is
# either printed in the divider or, when the divider omits it (the chat UI omits the
# year only for the current year), the capture year; a year-less date after the
# capture day is rejected, never moved to another year. Weekday dividers: no anchor.
VERSION_ABS='physical_section_capture_date_v2'
YEAR_RULES=('label_year','capture_year')
ZONE=ZoneInfo('Asia/Shanghai')
FACT_KEYS=('type','sender','text','quote','time_section','shared_history')
def digest(v):return hashlib.sha256(json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def message_digest(m):
 values={k:m[k]for k in FACT_KEYS if k in m}
 for k in('sender_unknown','uncertain','unrecognized','numbers_corrected','date_conflict','quote_conflict','conflict_resolved'):
  if values.get(k)is False:values.pop(k,None)
 for k in('uncertain_parts','conflict_variants'):
  if values.get(k)==[]:values.pop(k,None)
 if not values.get('quote'):values.pop('quote',None)
 return digest(values)
def fail(code):raise ValueError('message_date_anchor_'+code)
def section_date(label,interval):
 if not isinstance(interval,dict)or set(interval)!={'started_epoch','finished_epoch','small_sha256','full_sha256'}:fail('capture_interval')
 a,b=interval['started_epoch'],interval['finished_epoch']
 if any(type(x)not in(int,float)or not math.isfinite(x)for x in(a,b))or not(0<a<=b and b-a<=120):fail('capture_interval')
 start,end=(datetime.fromtimestamp(x,ZONE)for x in(a,b))
 if start.date()!=end.date():fail('capture_crosses_midnight')
 # Only complete UI labels: relative day or bare today clock, no weekday/year inference.
 match=re.fullmatch(r'(?:(今天|昨天|前天)\s+)?(\d{1,2}):(\d{2})',label)
 if not match:fail('unsupported_section')
 h,n=int(match[2]),int(match[3])
 if h>23 or n>59:fail('section_clock')
 day=start.date()-timedelta(days={'今天':0,'昨天':1,'前天':2}[match[1]or'今天'])
 if day==start.date()and (h,n)>(start.hour,start.minute):fail('section_after_capture')
 return day.isoformat(),f'{h:02d}:{n:02d}'
def section_date_abs(label,interval):
 if not isinstance(interval,dict)or set(interval)!={'started_epoch','finished_epoch','small_sha256','full_sha256'}:fail('capture_interval')
 a,b=interval['started_epoch'],interval['finished_epoch']
 if any(type(x)not in(int,float)or not math.isfinite(x)for x in(a,b))or not(0<a<=b and b-a<=120):fail('capture_interval')
 start,end=(datetime.fromtimestamp(x,ZONE)for x in(a,b))
 if start.date()!=end.date():fail('capture_crosses_midnight')
 match=re.fullmatch(r'(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日\s+(\d{1,2}):(\d{2})',label)
 if not match:fail('unsupported_section')
 h,n=int(match[4]),int(match[5])
 if h>23 or n>59:fail('section_clock')
 rule='label_year'if match[1]else'capture_year'
 y=int(match[1])if match[1]else start.year
 try:day=datetime(y,int(match[2]),int(match[3])).date()
 except ValueError:fail('section_date')
 if day>start.date()or(day==start.date()and(h,n)>(start.hour,start.minute)):fail('section_after_capture')
 if rule=='capture_year'and day.year!=start.year:fail('section_year')
 return day.isoformat(),f'{h:02d}:{n:02d}',rule
def eligible(m):
 return(m.get('type')=='text'and ('shared_history'not in m or m['shared_history']is False) and isinstance(m.get('text'),str)and bool(m['text'].strip())
  and not any(m.get(k)for k in('sender_unknown','uncertain','uncertain_parts','unrecognized','numbers_corrected','date_conflict','quote_conflict','conflict_resolved','conflict_variants'))
  and all(m[k]is True for k in('date_checked','numbers_checked')if k in m))
def validate(anchor,message,job,index):
 fields={'version','job_id','message_index','message_sha256','date','timezone','section_label','section_clock','section_clock_is_exact_message_time','capture_interval','physical_source','supplier_commitment_inferred'}
 absolute=isinstance(anchor,dict)and anchor.get('version')==VERSION_ABS
 if absolute:fields=fields|{'year_rule'}
 if not isinstance(anchor,dict)or set(anchor)!=fields:fail('shape')
 if (anchor['version']not in(VERSION,VERSION_ABS)or anchor['job_id']!=job or type(index)is not int or type(anchor['message_index'])is not int or anchor['message_index']!=index
     or anchor['message_sha256']!=message_digest(message)or not eligible(message)
     or anchor['timezone']!='Asia/Shanghai'or anchor['section_label']!=message.get('time_section')
     or anchor['section_clock_is_exact_message_time']is not False or anchor['supplier_commitment_inferred']is not False):fail('message_binding')
 if absolute:
  day,clock,rule=section_date_abs(anchor['section_label'],anchor['capture_interval'])
  if anchor['year_rule']!=rule:fail('year_rule')
 else:day,clock=section_date(anchor['section_label'],anchor['capture_interval'])
 if(anchor['date'],anchor['section_clock'])!=(day,clock):fail('derived_date')
 p=anchor['physical_source'];keys={'screen','parent_id','body_slot','marker_slot','manifest_sha256','body_response_sha256','marker_response_sha256','body_identity_sha256','marker_identity_sha256','full_sha256','small_sha256'}
 if not isinstance(p,dict)or set(p)!=keys or type(p['screen'])is not int or p['screen']<0:fail('physical_shape')
 if not re.fullmatch(r'B\d+',p['body_slot'])or not re.fullmatch(r'G\d+',p['marker_slot']):fail('physical_slot')
 if any(not isinstance(p[k],str)or not re.fullmatch('[a-f0-9]{64}',p[k])for k in keys-{'screen','body_slot','marker_slot'}):fail('physical_hash')
 if any(p[k]!=anchor['capture_interval'][k]for k in('small_sha256','full_sha256')):fail('capture_source')
 return deepcopy(anchor)
def make(message,job,index,interval,physical,allow_absolute=False):
 if not eligible(message):return None
 extra={}
 try:day,clock=section_date(message.get('time_section',''),interval);version=VERSION
 except ValueError:
  if not allow_absolute:return None
  try:day,clock,rule=section_date_abs(message.get('time_section',''),interval)
  except ValueError:return None
  version=VERSION_ABS;extra={'year_rule':rule}
 a={**extra,'version':version,'job_id':job,'message_index':index,'message_sha256':message_digest(message),'date':day,'timezone':'Asia/Shanghai','section_label':message['time_section'],'section_clock':clock,'section_clock_is_exact_message_time':False,'capture_interval':deepcopy(interval),'physical_source':deepcopy(physical),'supplier_commitment_inferred':False}
 return validate(a,message,job,index)
def validate_map(anchors,messages,job):
 if not isinstance(anchors,dict)or len(anchors)>len(messages):fail('map')
 for k,a in anchors.items():
  if not isinstance(k,str)or not re.fullmatch(r'0|[1-9]\d*',k)or int(k)>=len(messages):fail('index')
  validate(a,messages[int(k)],job,int(k))
 return deepcopy(anchors)
def validate_job_map(anchors,messages,job):
 if not isinstance(job,dict)or job.get('status')!='succeeded'or job.get('type')!='read_messages':fail('successful_job')
 validate_map(anchors,messages,job.get('id'))
 def event_time(value):
  if not isinstance(value,str):fail('job_time')
  if value.endswith(' CST'):return datetime.strptime(value,'%Y-%m-%d %H:%M:%S CST').replace(tzinfo=ZONE).timestamp()
  try:value=datetime.fromisoformat(value.replace('Z','+00:00'))
  except ValueError:fail('job_time')
  if value.tzinfo is None:fail('job_time')
  return value.timestamp()
 start,end=event_time(job.get('started_at')),event_time(job.get('finished_at'))
 if start>end:fail('job_order')
 for a in anchors.values():
  interval=a['capture_interval']
  if not(start-1<=interval['started_epoch']<=interval['finished_epoch']<=end+1):fail('capture_outside_job')
 return deepcopy(anchors)

import json,time,shutil
from pathlib import Path
from PIL import Image
from tools.video.ipod_ctl import IPod,KEY_MENU,KEY_SELECT,KEY_PLAY,KEY_NEXT
from tools.video.read_ui_snapshot import read_snapshot
from tools.video.read_stock_position import positions
from tools.video.ui_snapshot_guard import validate_snapshot
import os
B=Path('local');CAM=Path(os.getenv('VIDEO_CAMERA', 'local/latest.jpg'))
def save(name,r): (B/name).write_text(json.dumps(r,indent=2)+'\n')
def event(kind,**r):
 with (B/'device-events.jsonl').open('a') as f:f.write(json.dumps(({"epoch":time.time(),"kind":kind}|r))+'\n')
def state(ip):
 deadline=time.monotonic()+8
 while True:
  s=read_snapshot(ip)
  if s['stable'] and not s['slide'] and not s['dispatch_depth']:return s
  event('settle-probe',snapshot=s)
  assert time.monotonic()<deadline,('SETTLE_TIMEOUT',s)
  time.sleep(.15)
def key(ip,k,hold=80,popup=False):
 s=state(ip)
 if popup:assert s['menu_id']==0x5f77 and s['popup_flags']==1,s
 else:assert not s['popup_flags'],s
 if k==KEY_SELECT and hold<400:assert s['np_mode']==0xffffffff,'NO NP SELECT'
 event('key',code=k,hold=hold,before=s);ip.key(k,hold_ms=hold);time.sleep(.6)
 return state(ip)
def back(ip):
 s=state(ip);event('Back',before=s);ip.key(KEY_MENU);time.sleep(.8);after=state(ip)
 if not s['backlight']:
  time.sleep(2.5);after=state(ip)
  fields=('menu_id','focus_id','np_mode','selected_row')
  if after['backlight'] and all(after[k]==s[k] for k in fields):
   event('Back-wake-only',before=s,after=after);ip.key(KEY_MENU);time.sleep(.8);after=state(ip)
 return after
def main(ip):
 for step in range(16):
  s=state(ip)
  if s['popup_flags']:
   assert s['menu_id']==0x5f77 and s['focus_id']==0x5f73 and s['controller_screen_id']==0x5f77,s
   event('Main-dismiss-owned-Options',before=s);back(ip);continue
  if s['menu_id']==0x5e1e and s['backlight']:return validate_snapshot(s,menu=0x5e1e)
  back(ip)
 raise RuntimeError('MAIN_STEP_LIMIT')
def row(ip,target):
 s=state(ip);assert s['np_mode']==0xffffffff and s['selected_row']!=0xffffffff,s
 menu=s['menu_id'];popup=s['popup_flags'];history=[];activity=time.monotonic()
 for _ in range(1400):
  s=state(ip);assert s['menu_id']==menu and s['popup_flags']==popup,s
  if s['selected_row']==target:return s
  if time.monotonic()-activity>15 and menu==0x6381 and s['controller_screen_id']==0x410e and not popup:
   before=s;key(ip,KEY_SELECT,700);deadline=time.monotonic()+8
   while True:
    s=state(ip)
    if s['menu_id']==0x5f77 and s['popup_flags']==1:break
    assert time.monotonic()<deadline,('SCROLL_KEEPALIVE_POPUP_MISSING',s);time.sleep(.15)
   back(ip);s=state(ip);assert s['menu_id']==menu and s['selected_row']==before['selected_row'] and not s['popup_flags'],s
   event('scroll-keepalive',before=before,after=s);activity=time.monotonic();continue
  history.append(s['selected_row']);assert len(history)<16 or len(set(history[-16:]))>1,('NO_WHEEL_PROGRESS',target,s)
  delta=max(-127,min(127,(target-s['selected_row'])*32))
  event('wheel',delta=delta,before=s);ip.scroll(delta,pause=.4)
 raise RuntimeError('ROW LIMIT')
def choose(ip,target):
 s=row(ip,target);return key(ip,KEY_SELECT,popup=bool(s['popup_flags']))
def np(ip):main(ip);choose(ip,6);return validate_snapshot(state(ip),mode=1)

#!/usr/bin/env python3
"""Read diagnostic RAM through bounded K/Y autosense pages only.

No keys, wheel, memory data-IN, reset, explicit REQUEST SENSE, or playback action.
Run only against an installed qualified transition_trace image (test or release).
"""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
import argparse,json,struct,time
from tools.video.ipod_ctl import IPod,SCSIError
MAGIC=0x54303933;BUILD=0x09300004;BUILDS=(0x09300001,0x09300002,0x09300003,BUILD);SIZE=65108;LEGACY_SIZE=62032;HEADER_WORDS=148;HEADER_BYTES=592;SLOTS=228;FAILURE_OFFSET=58960
KINDS={1:'dispatch_enter',2:'dispatch_return',3:'acquire_enter',4:'retire_enter',5:'wake_decision',6:'timer_schedule',7:'consumer_enter',8:'consumer_return',9:'canvas_paint',10:'key_input',11:'pcmq_wait_enter',12:'pcmq_wake_return',13:'dma_retire',16:'np_event_enter',17:'np_event_return',18:'np_key_enter',19:'np_key_return',20:'natural_next_enter',21:'natural_next_return',22:'eof_publish',23:'tail_pump',24:'eof_enter',25:'eof_return',26:'native_length_override',27:'select_record',28:'albums_bind',29:'albrows_why'}
FAILURE_REASONS={1:'pcmq_extent',2:'active_slot_count',3:'allocated_slot_count',4:'queue_index',5:'descriptor_table_extent',6:'reclaim_pcmq_extent',7:'reclaim_step_cap',8:'reclaim_descriptor_validation',9:'sw_slot_state_notify_or_mask',24:'dma_reclaim_fail_safe',25:'capture_submit_reclaim_fail_safe',26:'pre_submit_reclaim_fail_safe',27:'post_submit_reclaim_fail_safe',28:'reclaim_cap_exhausted',29:'join_bounds',30:'tail_pump_descriptor',31:'tail_pump_destination'}
FAILURE_FIELDS=('count','source_line','caller_lr','usec','pcmq','nslots','alloc_slots','idx1','idx4','descriptor_base','slot_address','slot_bytes','slot_word2','slot_word3','slot_state_word','slot_mask','slot_notify_word','track_gen','play_gen','eof_next_eoq','ring_bytes','stream_state','disabled_gen','last_eof_gen')
def decode_failure(i,w):
 return dict(core=i//32,reason=i%32,check=FAILURE_REASONS.get(i%32,'bounds_site_'+str(i%32)),**dict(zip(FAILURE_FIELDS,w)))
def decode(raw):
 h=struct.unpack_from('<148I',raw)
 if h[0]!=MAGIC or h[1] not in BUILDS or h[3]!=(SIZE if h[1]==BUILD else LEGACY_SIZE):raise ValueError('Not this diagnostic build')
 slots=SLOTS if h[1]==BUILD else 240
 records=[]
 for lane in range(4):
  seq=h[4+lane];cursor=h[8+lane];count=min(seq,slots)
  if cursor>=slots:raise ValueError('Invalid lane cursor')
  for j in range(count):
   slot=(cursor-count+j)%slots;w=struct.unpack_from('<16I',raw,HEADER_BYTES+(lane*slots+slot)*64)
   # Header is read before the slots. A live lane can advance during USB
   # acquisition; commit double-reads, not the old header sequence, establish
   # slot stability. The raw image leaves rejected slots at 0xffffffff.
   if w[0]==0xffffffff:continue
   records.append(dict(lane=lane,sequence=w[0],usec=w[1],kind=KINDS.get(w[2],str(w[2])),depth=w[3],args=w[4:8],pc=w[8],lr=w[9],focus=w[10],canvas=w[11],art_owner=w[12],pending_gen=w[13],wake_gen=w[14],eof_gen=w[15]))
 return {'header':h,'records':records,'np_visibility_encoding':('scrubber bit 0; body identity bits 1/2; normal visible bit 3; art visible bit 4' if h[1]>=0x09300002 else 'scrubber visibility only'),'failures':[decode_failure(i,w) for i in range(64) if h[1]==BUILD and (w:=struct.unpack_from('<24I',raw,FAILURE_OFFSET+i*96))[0] not in (0,0xffffffff)],'UI_retention':('UI input/dispatch and its consumers protected from audio; NP timer records sampled 1/16 with complete counters' if h[1]>=0x09300003 else 'legacy lanes; raw input may be overwritten before camera check'),'ordering':'within each lane by sequence only; non-atomic live read; microsecond counter wraps','initial_header_sequence_is_not_a_snapshot':True}
def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True);p.add_argument('--offline',type=Path);a=p.parse_args()
 a.output.mkdir(parents=True,exist_ok=False)
 if a.offline:raw=a.offline.read_bytes()
 else:
  from tools.video.video_port import video_usb_dir;port=video_usb_dir()
  devnum=(port/'devnum').read_text().strip()
  with IPod() as ip,(a.output/'reads.jsonl').open('w') as log:
   def half(off):
    assert 0<=off<SIZE//2
    cdb=bytes([0xf7,0x42,ord('K'),off>>8,off&255,ord('Y'),0,0,0,0])
    try:ip.cdb(cdb)
    except SCSIError as e:
     if (e.status,e.host_status,e.driver_status)!=(2,0,8) or len(e.sense)<14:raise
     value=int.from_bytes(e.sense[12:14],'big')
     log.write(json.dumps({'epoch':time.time(),'offset_halfwords':off,'value':value,'cdb':cdb.hex()})+'\n');log.flush();return value
    raise RuntimeError('Missing autosense')
   def span(off,n):return b''.join(struct.pack('<H',half(i)) for i in range(off,off+n))
   header=span(0,HEADER_WORDS*2);h=struct.unpack('<148I',header)
   assert h[0]==MAGIC and h[1] in BUILDS and h[3]==(SIZE if h[1]==BUILD else LEGACY_SIZE),'Refuse unknown/stale diagnostic build'
   slots=SLOTS if h[1]==BUILD else 240
   raw=bytearray(b"\xff"*SIZE);raw[:HEADER_BYTES]=header
   # Read persistent failure snapshots before the hot rings; no mutating command.
   if h[1]==BUILD:
    for i in range(64):
     off=FAILURE_OFFSET//2+i*48;first=span(off,2)
     if first==b'\0'*4:raw[off*2:off*2+96]=b'\0'*96;continue
     record=span(off,48);last=span(off,2)
     if first==record[:4]==last:raw[off*2:off*2+96]=record
   def stable_record(off):
    first=span(off,2);record=span(off,32);last=span(off,2)
    if first==record[:4]==last:raw[off*2:off*2+64]=record
   # Preserve rare CPU UI lifecycle transitions before reading hundreds of
   # periodic NP timer pairs. This is still a read-only, non-atomic capture.
   for j in range(min(h[6],slots)):
    slot=(h[10]-1-j)%slots;off=HEADER_WORDS*2+(2*slots+slot)*32
    kind=half(off+4)
    important=kind in (1,2,7,8,10,18,19,20,21,22,24,25)
    if kind in (16,17):important=half(off+(10 if kind==16 else 14))!=9
    if important:stable_record(off)
   # Never write/freeze the recorder: double-read each commit and reject changed slots.
   for lane in (2,3,0,1):
    for j in range(min(h[4+lane],slots)):
     slot=(h[8+lane]-1-j)%slots;off=HEADER_WORDS*2+(lane*slots+slot)*32
     if raw[off*2:off*2+4]!=b'\xff'*4:continue
     stable_record(off)
   assert (port/'devnum').read_text().strip()==devnum,'Device re-enumerated during read'
 (a.output/'trace.bin').write_bytes(raw);decoded=decode(raw);(a.output/'trace.json').write_text(json.dumps(decoded,indent=2));print(json.dumps({'records':len(decoded['records']),'output':str(a.output)}))
if __name__=='__main__':main()

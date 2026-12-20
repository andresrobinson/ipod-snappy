#!/usr/bin/env python3
"""Fixed UI snapshot via zero-data K/Y autosense; no F7 52.

Use one serialized transport/acquisition. Default: 25 halfwords at 0x8200. --full: detailed fields at 0x8000.
The first offset latches a sample published by existing UI callbacks (at most
10 Hz); USB never samples UI objects or framebuffer. Backlight GPIO is live;
remaining offsets only read it. Acquire before input/after return, otherwise
at intervals >=5 seconds. A checksum describes framebuffer RAM, not LCD DMA
completion. Unknown fields and unstable samples must refuse navigation.
"""
import json
import fcntl
from tools.video.ipod_ctl import IPod, SCSIError
BASE = 0x8000
NAMES = ('magic version sequence start_us mmv focus focus_id menu focus_vtable '
         'controller controller_vtable menu_id selected_row menu_title_id np_mode '
         'popup_flags body_bits scrub_visible canvas_ready star_drawn star_xy '
         'star_wh backlight star_checksum title_checksum slide dispatch_depth '
         'end_us focus_after menu_after stable commit star_pixels_matching star_pixels_expected controller_screen_id bytes pane_5fdd_flags pane_5fe0_flags pane_5fe1_flags pane_5fe3_flags pane_5fe4_flags pane_5fe5_flags pane_5fe7_flags progress progress_vtable progress_flags progress_value progress_min progress_max progress_style progress_ids progress_options').split()

def read_snapshot(ip, *, full=False):
    with open("local/video-snapshot.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not full:
            first=_half(ip,0x8200)
            if first==0x5549:
                return decode_compact([first]+[_half(ip,0x8200+i) for i in range(1,25)])
            if first!=0xffff:
                raise RuntimeError('Unknown compact UI snapshot')
        return _read_snapshot(ip)

def _half(ip,off):
    try:
        ip.cdb(bytes((0xf7,0x42,ord('K'),off>>8,off&255,ord('Y'),0,0,0,0)))
    except SCSIError as exc:
        if (exc.status,exc.host_status,exc.driver_status)!=(2,0,8) or len(exc.sense)<14:
            raise
        return int.from_bytes(exc.sense[12:14],'big')
    raise RuntimeError('Missing UI snapshot autosense')

def decode_compact(h):
    if len(h)!=25 or h[:2]!=[0x5549,3] or h[2:4]!=h[23:25] or h[8]&0xc000:
        raise RuntimeError('Unknown/torn compact UI snapshot')
    mode=h[8]&255
    if mode not in (1,2,3,255):raise RuntimeError('Unknown compact NP mode')
    def word(i):return h[i]|h[i+1]<<16
    x,y=h[12]>>8,h[12]&255;w,height=h[13]>>8,h[13]&255
    if not (w and height and x+w<=320 and y+height<=240):
        raise RuntimeError('Invalid compact star bounds')
    return dict(magic=0x55493039,version=3,sequence=word(2),commit=word(23),
                focus_id=h[4],menu_id=h[5],selected_row=h[6] if h[6]!=65535 else 0xffffffff,
                menu_title_id=h[7] if h[7]!=65535 else 0xffffffff,
                np_mode=mode if mode!=255 else 0xffffffff,popup_flags=h[9],body_bits=h[10],
                scrub_visible=h[11],backlight=(h[8]>>8)&1,star_drawn=(h[8]>>9)&1,
                stable=(h[8]>>10)&1,canvas_ready=255 if h[8]&(1<<11) else 0,
                slide=(h[8]>>12)&1,dispatch_depth=(h[8]>>13)&1,
                star_xy=x<<16|y,star_wh=w<<16|height,
                star_checksum=word(14),title_checksum=word(16),
                star_pixels_matching=h[18],star_pixels_expected=h[19],
                controller_screen_id=word(20),duration_us=h[22],
                compact=True,payload_bytes=50,detailed_bytes=208)

def _read_snapshot(ip):
    halves = []
    off=BASE
    total=72
    while off < BASE+total:
        halves.append(_half(ip,off))
        if len(halves)==4:
            version=halves[2]|halves[3]<<16
            if version in (2,3):total=104
            elif version!=1:raise RuntimeError('Unknown UI snapshot version')
        off+=1
    words = [halves[i] | halves[i+1] << 16 for i in range(0, total, 2)]
    if words[0]!=0x55493039 or words[1] not in (1,2,3) or words[2] != words[31]:
        raise RuntimeError('Unknown/torn UI snapshot')
    if words[35] != len(words)*4:
        raise RuntimeError('UI snapshot size/version mismatch')
    result = dict(zip(NAMES, words))
    if words[1]==1:
        result["controller_screen_id"]=None  # Schema 1 did not type-check this field.
    if words[1]<3:
        result['legacy_control_63c4_visible']=result['scrub_visible']
        result['firmware_np_mode']=result['np_mode']
        result['scrub_visible']=None
        if result['body_bits']==7:result['np_mode']=0xffffffff
    result['active_np_panes']=([int(k[5:9],16) for k,v in result.items()
                              if k.startswith('pane_') and (v&0x1800)==0x800]
                             if result['body_bits']==7 else [])
    result['duration_us'] = (words[27] - words[3]) & 0xffffffff
    return result

if __name__ == '__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--full',action='store_true',help='Read the detailed native pane/control evidence')
    args=parser.parse_args()
    with IPod() as ip:
        print(json.dumps(read_snapshot(ip,full=args.full),indent=2))

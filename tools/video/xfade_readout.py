#!/usr/bin/env python3
"""Read test-only K/X pages using SG_IO autosense, never REQUEST SENSE."""
import json
from tools.video.ipod_ctl import IPod, SCSIError


SKIP_CODES = dict(enumerate([
    'NONE', 'MIX_COMPLETED', 'MODE_OFF', 'BOOT_OR_SESSION_DISABLED',
    'REPEAT_ONE', 'EOQ_NO_NEXT', 'SAME_TRACK', 'CONSEC_ALBUM',
    'SR_OR_FMT_MISMATCH', 'SHORT_OR_ZERO_LEN', 'BOUNDS_OPEN_OR_META',
    'BOUNDS_PCMQ', 'SLOTS_16_NOT_64', 'SCRUB_JUMP', 'RUNWAY_PRE_EOF_4A',
    'RUNWAY_AT_EOF_4B', 'RUNWAY_LATE_B_PUMP_4C', 'UNEXPECTED_B_SKIP',
    'RECLAIM_FAIL', 'ALLOC_OOM', 'LENGTH_METADATA_MISMATCH', 'MIX_TIMEOUT']))

def decode(page, sense):
    if len(sense) < 14 or sense[0] & 0x7f not in (0x70, 0x71):
        raise ValueError('Missing fixed-format autosense')
    asc, ascq = sense[12:14]
    result = dict(page=page, sense=sense.hex(), asc=asc, ascq=ascq)
    if page == 0 and asc & 0xf0 == 0xa0:
        result.update(init_state=asc & 3, diagnostic_marker=bool(asc & 4), disabled=bool(asc & 8), abort_reason=ascq)
    elif page == 1 and asc == 0xb0:
        result.update(preferences_byte=ascq, crossfade_mode=['off','2s','4s','6s'][(ascq >> 4) & 3])
    elif 2 <= page <= 7 and (asc, ascq) == (0xc0, 0xff):
        result.update(ready=False)
    elif page == 2 and asc & 0xf0 == 0xc0:
        result.update(ready=True, state=asc & 3, slots=64 if asc & 4 else 16,
                      next_ok=bool(asc & 8), last_skip_code=ascq,
                      last_skip=SKIP_CODES.get(ascq, 'UNKNOWN'))
    elif page == 3:
        result.update(track_gen=asc, join_attempts=ascq)
    elif page == 4:
        result.update(captures=asc, mixes_started=ascq)
    elif page == 5:
        result.update(mixes_done=asc, runway_errors=ascq)
    elif page == 7:
        result.update(first_alloc_event=ascq)
    elif page == 16 and asc == 0xd0:
        result.update(declick_ramps=ascq)
    elif page == 6:
        result.update(bounds_errors=asc, aborts=ascq & 15,
                      fmt_mismatches=(ascq >> 4) & 7, session_disabled=bool(ascq & 128))
    else:
        raise ValueError(f'Unexpected page {page} ASC/ASCQ {asc:02x}/{ascq:02x}')
    return result


def read_pages(ip):
    pages = []
    for page in range(8):
        try:
            ip.cdb(bytes([0xf7,0x42,ord('K'),page,0,ord('X'),0,0,0,0]))
        except SCSIError as exc:
            result = decode(page, exc.sense)
            result.update(status=exc.status, host_status=exc.host_status, driver_status=exc.driver_status)
            pages.append(result)
        else:
            raise RuntimeError('Diagnostic command unexpectedly returned no sense')
    return pages

if __name__ == '__main__':
    with IPod() as ip:
        print(json.dumps(read_pages(ip), indent=2))

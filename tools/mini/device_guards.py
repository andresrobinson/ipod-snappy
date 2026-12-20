"""Fail-closed Mini input and ratings guards. No overlay inference from playback position."""
import struct
from pathlib import Path

class GuardFailure(RuntimeError):
    pass

SCR_NP = 0xFF3E

def require_scrub(state):
    # List navigation remains available only with stock ListView row evidence.
    # Rating always wins over any stale or inconsistent screen/row fields.
    if (state.get('overlay') == 'rating' or state.get('np_mode') == 2 or
            state.get('overlay_view_id') == 0x263a):
        raise GuardFailure(f"INPUT BLOCKED: rating overlay: {state}")
    screen = state.get('screen_id')
    if screen not in (None, 0, SCR_NP) and state.get('row', -1) >= 0:
        return
    if not (screen == SCR_NP and state.get('overlay') == 'scrub' and
            state.get('overlay_protocol') == 'OVL1' and state.get('np_mode') == 1 and
            state.get('overlay_view_id') == 0x2639 and state.get('scrub_armed') == 1):
        raise GuardFailure(f"INPUT BLOCKED: scrub overlay unverified: {state}")

def ratings(root):
    p = Path(root) / 'iPod_Control/iTunes'
    db = (p / 'iTunesDB').read_bytes()
    q = db.find(b'mhlt')
    if q < 0:
        raise GuardFailure('Missing track list')
    h, n = struct.unpack_from('<II', db, q + 4)
    q += h
    rows = []
    for _ in range(n):
        if db[q:q+4] != b'mhit':
            raise GuardFailure('Invalid track record')
        size = struct.unpack_from('<I', db, q+8)[0]
        rows.append((f'{struct.unpack_from("<Q", db, q+0x70)[0]:016x}', db[q+0x1f]))
        q += size
    if not (p / 'Play Counts').exists():
        # Right after a host sync libgpod has consumed Play Counts; the
        # firmware recreates it on the next play. The DB rating is then the
        # effective rating (play-count rating None).
        return {tid: (r, None) for tid, r in rows}
    pc = (p / 'Play Counts').read_bytes()
    magic, h, z, count = struct.unpack_from('<4sIII', pc)
    if magic != b'mhdp' or count != n or z < 16 or len(pc) != h+z*count:
        raise GuardFailure('Unrecognized Play Counts layout')
    return {tid: (r, struct.unpack_from('<I', pc, h+i*z+12)[0]) for i,(tid,r) in enumerate(rows)}

def compare_ratings(before, after):
    changes = [f'{tid}: {before.get(tid)} -> {after.get(tid)}' for tid in sorted(before.keys() | after.keys()) if before.get(tid) != after.get(tid)]
    if changes:
        raise GuardFailure('RATINGS CHANGED (DBID: DB/Play Counts ratings):\n' + '\n'.join(changes))

def ensure_session():
    """Device test entry hook: re-exec under the shared ratings runner."""
    import os
    import subprocess
    import sys
    if os.environ.get('MINI_RATINGS_SESSION'):
        return
    if __name__ == '__main__':
        raise GuardFailure('Guard module is not a test entry point')
    runner = Path(__file__).resolve().with_name('guarded_device_test.py')
    raise SystemExit(subprocess.call([sys.executable, str(runner), sys.executable, *sys.argv]))

#!/usr/bin/env python3
"""Dev-only live USB control channel for iPod Mini 2G (05ac:1205) built with PATCH_LIVE_FB.

Commands:
  state                          Read live UI/playback state (F7 53)
  key <select|menu|play|next|prev> [--hold|--down|--up]
                                 Inject a button press/hold (F7 4B 01)
  wheel <ticks>                  Inject raw click-wheel ticks (5 ticks ~= 1 row at 1x) (F7 4B 02)
  goto <row> [--select]          Closed-loop scroll to exact highlighted row (optional Select)
  eject                          Eject Disk Mode into normal UI (keep USB F7 channel alive)
"""
import argparse, ctypes, errno, fcntl, glob, os, struct, subprocess, sys, time

from pathlib import Path

from device_guards import GuardFailure, require_scrub

# Static stock View identity plus stock scrub-arm byte; legacy replies fail closed.
VERIFIED_OVERLAY_SUPPORT = True

SG_IO = 0x2285
SG_DXFER_NONE = -1
SG_DXFER_FROM_DEV = -3

KEY_MAP = {
    'play':   0x10,
    'menu':   0x6e,
    'select': 0x6f,
    'next':   0x0b,
    'prev':   0x0c,
}

class SgIoHdr(ctypes.Structure):
    _fields_ = [
        ('interface_id', ctypes.c_int),
        ('dxfer_direction', ctypes.c_int),
        ('cmd_len', ctypes.c_ubyte),
        ('mx_sb_len', ctypes.c_ubyte),
        ('iovec_count', ctypes.c_ushort),
        ('dxfer_len', ctypes.c_uint),
        ('dxferp', ctypes.c_void_p),
        ('cmdp', ctypes.c_void_p),
        ('sbp', ctypes.c_void_p),
        ('timeout', ctypes.c_uint),
        ('flags', ctypes.c_uint),
        ('pack_id', ctypes.c_int),
        ('usr_ptr', ctypes.c_void_p),
        ('status', ctypes.c_ubyte),
        ('masked_status', ctypes.c_ubyte),
        ('msg_status', ctypes.c_ubyte),
        ('sb_len_wr', ctypes.c_ubyte),
        ('host_status', ctypes.c_ushort),
        ('driver_status', ctypes.c_ushort),
        ('resid', ctypes.c_int),
        ('duration', ctypes.c_uint),
        ('info', ctypes.c_uint),
    ]


def mini_serial(path):
    if 'MINI_SERIAL' in os.environ:
        return os.environ['MINI_SERIAL']
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        return None


MINI_SERIAL = mini_serial(Path(__file__).resolve().parents[2] / 'local/mini/serial')


class AmbiguousMini(RuntimeError):
    pass


def find_mini_usb_dir():
    if not MINI_SERIAL:
        raise RuntimeError("Set MINI_SERIAL")
    USB_ROOT = os.path.join(os.getenv("IPOD_SYSFS", "/sys"), "bus/usb/devices")
    matches = []
    for d in glob.glob(USB_ROOT + '/*'):
        try:
            def attr(name):
                with open(os.path.join(d, name)) as f:
                    return f.read().strip()
            if (attr('idVendor'), attr('idProduct')) == ('05ac', '1205') and attr('serial') == MINI_SERIAL:
                matches.append(d)
        except FileNotFoundError:
            continue
    if len(matches) > 1:
        raise AmbiguousMini('Multiple USB devices match the test Mini serial')
    return matches[0] if matches else None


def mini_node(kind):
    usb = find_mini_usb_dir()
    if not usb:
        raise RuntimeError('Pinned Mini not found')
    nodes = glob.glob(f'{usb}:*/host*/target*/*/{kind}')
    if len(nodes) > 1:
        raise AmbiguousMini(f'Multiple Mini nodes for {kind}')
    if not nodes or not os.path.realpath(nodes[0]).startswith(os.path.realpath(usb) + '/'):
        raise RuntimeError(f'Missing Mini node for {kind}')
    return os.path.join(os.getenv('IPOD_DEV_ROOT', '/dev'), os.path.basename(nodes[0]))


NODE_OPEN_TIMEOUT_S = 5.0
NODE_OPEN_RETRY_INTERVAL_S = 0.1


def open_device_node(path, flags=os.O_RDWR, *, timeout_s=NODE_OPEN_TIMEOUT_S,
                     interval_s=NODE_OPEN_RETRY_INTERVAL_S):
    """Open an sg/blk device node, retrying EACCES/ENOENT for up to timeout_s
    to ride out transient udev permission/creation races after USB re-enumeration."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return os.open(path, flags)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.ENOENT):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(interval_s, remaining))


def find_mini_sg():
    return mini_node('scsi_generic/sg*')


def find_mini_blk():
    return mini_node('block/sd*')


def sg_exec(sg_path, cdb, rx_len=0, timeout_ms=5000, *, input_guard=None):
    cdb = bytes(cdb)
    # Central choke point covers raw stress CDBs as well as helper calls.
    is_input = len(cdb) > 4 and cdb[0:2] == bytes([0xF7, 0x4B])
    before = None
    # Explicit overlay discovery session: the same audit token, with all wheel,
    # long-press and other key inputs rejected before ioctl. No mode inference.
    session = os.environ.get('MINI_RATINGS_SESSION')
    select_only = bool(session) and os.environ.get('MINI_SELECT_ONLY_SESSION') == session
    if is_input and select_only and not (
            len(cdb) == 10 and cdb[2] == 1 and
            cdb[3] in (KEY_MAP['select'], KEY_MAP['menu']) and cdb[4] == 0):
        raise GuardFailure('INPUT BLOCKED: Select-only session permits short Select/Menu only')
    if is_input:
        token = os.environ.get('MINI_RATINGS_SESSION')
        if not token or not os.path.isfile(token):
            raise GuardFailure('Run device tests through tools/guarded_device_test.py (ratings snapshot required)')
        before = read_state(sg_path)
        if input_guard is not None:
            input_guard(before)
        if cdb[2] == 2:
            require_scrub(before)
        if (not select_only and cdb[2] == 1 and cdb[3] == KEY_MAP['select'] and
                before.get('screen_id') == 0xff3e and
                not (before.get('overlay_protocol') == 'OVL1' and
                     before.get('np_mode') == 0 and before.get('overlay') == 'progress' and
                     before.get('overlay_view_id') == 0x2634)):
            raise GuardFailure('INPUT BLOCKED: Select requires verified progress overlay; use Menu to leave Now Playing')

    cdb_buf = (ctypes.c_ubyte * len(cdb))(*cdb)
    sense_buf = (ctypes.c_ubyte * 32)()
    rx_buf = (ctypes.c_ubyte * rx_len)() if rx_len > 0 else None

    hdr = SgIoHdr()
    hdr.interface_id = ord('S')
    hdr.dxfer_direction = SG_DXFER_FROM_DEV if rx_len > 0 else SG_DXFER_NONE
    hdr.cmd_len = len(cdb)
    hdr.mx_sb_len = 32
    hdr.dxfer_len = rx_len
    hdr.dxferp = ctypes.addressof(rx_buf) if rx_buf is not None else 0
    hdr.cmdp = ctypes.addressof(cdb_buf)
    hdr.sbp = ctypes.addressof(sense_buf)
    hdr.timeout = timeout_ms

    fd = open_device_node(sg_path, os.O_RDWR)
    try:
        if find_mini_sg() != sg_path:
            raise GuardFailure('Mini SG device changed')
        fcntl.ioctl(fd, SG_IO, hdr)
    finally:
        os.close(fd)
    if hdr.status != 0 or hdr.host_status != 0 or hdr.driver_status != 0:
        raise RuntimeError(f'SG_IO error: status={hdr.status} host={hdr.host_status} driver={hdr.driver_status}')
    if is_input and not select_only and cdb[2] == 1 and cdb[3] == KEY_MAP['select'] and before['screen_id'] == 0xFF3E:
        wait_scrub_after_select(sg_path, before['seq'])
    if rx_len and hdr.resid:
        raise RuntimeError('Incomplete USB transfer')
    return bytes(rx_buf) if rx_buf is not None else b''

def read_state(sg_path):
    cdb = bytes([0xF7, 0x53, 1, 0, 0, 0, 0, 0, 0, 0])
    return decode_state(sg_exec(sg_path, cdb, rx_len=48))

def decode_state(raw):
    if len(raw) < 32:
        raise RuntimeError('Truncated F7 state reply')
    magic, screen_id, hi_row, tid, pos_ms, dur_ms, seq, status = struct.unpack_from('<8I', raw)
    if magic != 0x534E5053:
        raise RuntimeError(f'Bad state magic: 0x{magic:08x} (build missing PATCH_LIVE_FB?)')
    state = {
        'screen_id': screen_id,
        'row': -1 if hi_row == 0xFFFFFFFF else hi_row,
        'tid': tid,
        'pos_ms': pos_ms,
        'dur_ms': dur_ms,
        'seq': seq,
        'status': status,
    }
    state.update(overlay='unknown', np_mode=255, overlay_protocol=None,
                 overlay_view_id=0, scrub_armed=255)
    if len(raw) >= 48:
        marker, mode, view, armed = struct.unpack_from('<4I', raw, 32)
        if marker == 0x4F564C31:
            state.update(overlay_protocol='OVL1', np_mode=mode,
                         overlay_view_id=view, scrub_armed=armed)
            expected = {0: (0x2634, 'progress'), 1: (0x2639, 'scrub'),
                        2: (0x263a, 'rating'), 3: (0x2637, 'volume')}
            if (screen_id == 0xff3e and mode in expected and
                    view == expected[mode][0] and (mode != 1 or armed == 1)):
                state['overlay'] = expected[mode][1]
    return state

def wait_seq(sg_path, prev_seq, timeout_s=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        st = read_state(sg_path)
        if st['seq'] != prev_seq:
            return st
        time.sleep(0.02)
    return read_state(sg_path)

def wait_scrub_after_select(sg_path, prev_seq, timeout_s=3.0):
    # The F7 sequence acknowledges queuing the stock key, before its redraw.
    # Read until identity settles; no wheel probes or extra Select presses.
    deadline = time.monotonic() + timeout_s
    state = wait_seq(sg_path, prev_seq, timeout_s=timeout_s)
    while True:
        try:
            require_scrub(state)
            if state.get('screen_id') == 0xff3e:
                return state
        except GuardFailure:
            if (state.get('overlay') == 'rating' or state.get('np_mode') == 2 or
                    state.get('overlay_view_id') == 0x263a):
                raise
        if time.monotonic() >= deadline:
            raise GuardFailure(f'INPUT BLOCKED: Select did not verify scrub: {state}')
        time.sleep(0.02)
        state = read_state(sg_path)

def send_key(sg_path, name, action=0, *, input_guard=None):
    before = read_state(sg_path)
    cdb = bytes([0xF7, 0x4B, 1, KEY_MAP[name], action, 0, 0, 0, 0, 0])
    sg_exec(sg_path, cdb, input_guard=input_guard)
    return wait_seq(sg_path, before['seq'])

def send_wheel(sg_path, ticks, *, input_guard=None):
    before = read_state(sg_path)
    t = max(-32768, min(32767, int(ticks))) & 0xFFFF
    cdb = bytes([0xF7, 0x4B, 2, (t >> 8) & 0xFF, t & 0xFF, 0, 0, 0, 0, 0])
    sg_exec(sg_path, cdb, input_guard=input_guard)
    return wait_seq(sg_path, before['seq'])

def goto_row(sg_path, target_row, max_iters=120):
    """Closed-loop scroll: inject wheel ticks in small batches, read row back, correct until exact."""
    # Prime newly-opened view's wheel accumulator
    send_wheel(sg_path, 0)
    time.sleep(0.06)
    st = read_state(sg_path)
    if st['row'] < 0:
        raise RuntimeError(f"Current screen 0x{st['screen_id']:04x} is not a list (row={st['row']})")

    for _ in range(max_iters):
        cur = st['row']
        diff = target_row - cur
        if diff == 0:
            return st
        sign = 1 if diff > 0 else -1
        ad = abs(diff)
        if ad >= 12:
            # Coarse batch (capped at 25 ticks = ~5 rows, fast with closed-loop feedback)
            ticks = sign * min(25, ad * 2)
            delay = 0.08
        elif ad >= 3:
            ticks = sign * 10
            delay = 0.14
        else:
            # Fine 1-row step at 1x speed (no acceleration)
            ticks = sign * 5
            delay = 0.24
        send_wheel(sg_path, ticks)
        time.sleep(delay)
        st = read_state(sg_path)
    raise RuntimeError(f"goto_row({target_row}) did not converge (stuck at row={st['row']})")

def fmt_state(st):
    return (f"screen=0x{st['screen_id']:04x} row={st['row']} tid=0x{st['tid']:08x} "
            f"pos={st['pos_ms']}ms/{st['dur_ms']}ms seq={st['seq']} status={st['status']}")

def main():
    ap = argparse.ArgumentParser(description='Live USB control channel for iPod Mini 2G (PATCH_LIVE_FB)')
    sub = ap.add_subparsers(dest='cmd', required=True)

    sub.add_parser('state', help='Read live UI/playback state')
    sub.add_parser('eject', help='Eject Disk Mode into normal UI')

    pk = sub.add_parser('key', help='Inject button press/hold')
    pk.add_argument('name', choices=sorted(KEY_MAP.keys()))
    pk.add_argument('--hold', action='store_true')
    pk.add_argument('--down', action='store_true')
    pk.add_argument('--up', action='store_true')

    pw = sub.add_parser('wheel', help='Inject raw wheel ticks (5 ticks ~= 1 row)')
    pw.add_argument('ticks', type=int)

    pg = sub.add_parser('goto', help='Closed-loop scroll to exact highlighted row')
    pg.add_argument('row', type=int)
    pg.add_argument('--select', action='store_true', help='Press Select once target row is reached')

    args = ap.parse_args()
    if args.cmd == 'eject':
        blk = find_mini_blk()
        subprocess.run(['eject', blk], check=True)
        print(f'Ejected {blk}')
        return

    if args.cmd in ('key', 'wheel', 'goto'):
        from device_guards import ensure_session
        ensure_session()
    sg = find_mini_sg()
    if args.cmd == 'state':
        print(fmt_state(read_state(sg)))
    elif args.cmd == 'key':
        action = 3 if args.hold else (1 if args.down else (2 if args.up else 0))
        st = send_key(sg, args.name, action)
        print(fmt_state(st))
    elif args.cmd == 'wheel':
        st = send_wheel(sg, args.ticks)
        print(fmt_state(st))
    elif args.cmd == 'goto':
        st = goto_row(sg, args.row)
        if args.select:
            time.sleep(0.15)
            st = send_key(sg, 'select', 0)
        print(fmt_state(st))

if __name__ == '__main__':
    main()

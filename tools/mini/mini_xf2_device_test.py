#!/usr/bin/env python3
"""Supervised Mini XF2 maintenance on Linux. See docs/tools.md."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import tempfile
import time

import device_guards as guards
import ipod_ctl as ctl
import mini_disk
import mini_xf2_arm as xf

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parents[1]
STATE = Path(os.environ.get('MINI_STATE') or ROOT / 'local/mini').expanduser()
TEST = 'b1779eb086ff0f3aa313f10d50ea43d7172e7f26a18a9de61ecc6d87dd1d3da7'
PREVIOUS = '3b74090b65d9ceb248b44787173d93cfe60cb0c79d6661cdd859456aa0ff347d'
STAGE1 = '37b14d08cd1f7daf08aad43aed459b3255ed8e8ccba6cc99d513c191b04a2ff2'
TOOLS_FW_SHA = '85fa24356675566c9d4bcb85bcbf8aed3ad569eb4016f0e35e96ee860e5e1e20'
RELEASE = '74c33059e37fe63c42f1304682b7407e98c58c5f7006c92fed97aeedbba57924'
STOCK_SHA = '68297a76cfde19473a3a04996fb88ccd6520b661dc279c1ddb3824d76a4d763a'
PART_SIZE, RELEASE_SIZE = 41094144, 4558336
MAIN, NP = 0x2512, 0xff3e
DISK = 0x3382


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load(path):
    return json.loads(path.read_text())


def save(path, value):
    with path.open('x') as f:
        json.dump(value, f, indent=2)
        f.flush()
        os.fsync(f.fileno())


def locate():
    usb = ctl.find_mini_usb_dir()
    check(usb, 'No matching Mini')
    return dict(serial=ctl.MINI_SERIAL, port=Path(usb).name,
                devnum=(Path(usb) / 'devnum').read_text().strip())


def state():
    try:
        return ctl.read_state(ctl.find_mini_sg())
    except RuntimeError as exc:
        # Stock Disk Mode (bootloader) and tool-less releases reject F7 53.
        # Accept that only when the Mini is already a populated disk with
        # both partitions: that is Disk Mode, entered by hand.
        if 'status=2' not in str(exc):
            raise
        b = ctl.find_mini_blk()
        size = int(Path(os.getenv('IPOD_SYSFS', '/sys'), 'block', Path(b).name, 'size').read_text())
        check(size > 0 and all(Path(b+i).is_block_device() for i in ('1', '2')),
              'Mini rejected the state read and is not a populated disk')
        return dict(screen_id=DISK, manual_disk_mode=True)


def wait_device(probe):
    end = time.monotonic() + 60
    while time.monotonic() < end:
        try:
            result = probe()
            if result:
                return result
        except ctl.AmbiguousMini:
            raise
        except (FileNotFoundError, RuntimeError):
            pass
        time.sleep(.4)
    raise TimeoutError('Mini did not re-enumerate in expected mode')


def wait_np_overlay(s, read_fn=state, timeout=1.5, interval=0.1):
    """Re-read transient NP 'unknown' overlay for up to timeout s (no keys sent)."""
    if s.get('screen_id') != NP or s.get('overlay') != 'unknown':
        return s
    deadline = time.monotonic() + timeout
    while (s.get('screen_id') == NP and s.get('overlay') == 'unknown' and
           not any(s.get(k) for k in ('physical_input', 'physical_key', 'physical_wheel', 'popup')) and
           s.get('status', 0) == 0 and s.get('np_mode') not in (2, 3) and
           s.get('overlay_view_id') not in (0x263a, 0x2637) and
           time.monotonic() < deadline):
        time.sleep(interval)
        s = read_fn()
    return s


def disk(reboot=False):
    first = state()
    check(not any(first.get(k) for k in ('physical_input', 'physical_key', 'physical_wheel', 'popup')),
          'Unexpected input')
    if first.get('manual_disk_mode'):
        # Apple Disk Mode has no REBT; the caller's eject boots the firmware.
        b = ctl.find_mini_blk()
        check(all(Path(b+i).is_block_device() for i in ('1', '2')), 'Missing Mini partitions')
        return b
    if reboot or first['screen_id'] != DISK:
        check(first['screen_id'] in (MAIN, NP, 0x334b, DISK), 'Need idle Main Menu or paused playback')
        if first['screen_id'] == NP:
            first = wait_np_overlay(first)
            check(not any(first.get(k) for k in ('physical_input', 'physical_key', 'physical_wheel', 'popup')),
                  'Unexpected input')
            check(first['screen_id'] == NP and first['overlay'] == 'progress', 'Unexpected overlay')
        time.sleep(1)
        check(first == state(), 'Input or playback detected')
        old = locate()
        try:
            ctl.sg_exec(ctl.find_mini_sg(), xf.vendor42(b'REBT'))
        except RuntimeError as exc:
            if 'host=7' not in str(exc):
                raise
        wait_device(lambda: locate() != old and state()['screen_id'] == DISK and
                    Path(ctl.find_mini_blk()+'2').is_block_device())
    b = ctl.find_mini_blk()
    check(all(Path(b+i).is_block_device() for i in ('1', '2')), 'Missing Mini partitions')
    return b


def unmounted(b):
    check(ctl.find_mini_blk() == b and state()['screen_id'] == DISK, 'Disk identity changed')
    for i in ('1', '2'):
        result = subprocess.run(['findmnt', '-nr', '-S', b+i], capture_output=True, timeout=5)
        check(result.returncode == 1, 'Require unmounted Mini partitions')


def audit_data(root, likes):
    control = root / 'iPod_Control'
    db = (control / 'iTunes/iTunesDB').read_bytes()
    rows = guards.ratings(root)
    count = struct.unpack_from('<I', db, db.index(b'mhlt') + 8)[0]
    check(count == len(rows) > 0, 'Missing or duplicate track IDs')
    pc_present = (control / 'iTunes/Play Counts').exists()
    check(likes['play_counts_present'] == pc_present and likes['summary']['device_tracks'] == count,
          'pull_likes did not read the same sources')
    prefs = (control / 'Device/Preferences').read_bytes()
    return dict(serial=ctl.MINI_SERIAL, track_count=count, database_sha256=sha(db),
                preferences_sha256=sha(prefs), shuffle_enabled=bool(prefs[0x18]),
                crossfade_enabled=bool(struct.unpack_from('<I', prefs, 0xb2c)[0] & (1 << 26)),
                ratings={k: [a, b, a == 100, b == 100] for k, (a, b) in rows.items()},
                pull_likes={k: likes[k] for k in ('summary', 'added_likes', 'removed_likes',
                                                  'unmatched_device_liked')})


def audit(out):
    check(not out.exists() and out.resolve() != (STATE / 'audit.json').resolve(),
          'Use a new host audit output path')
    b = disk()
    original = locate()
    unmounted(b)
    try:
        root = mini_disk.mount(b, writable=False)
        opts = subprocess.check_output(['findmnt', '-nr', '-S', b+'2', '-o', 'OPTIONS'],
                                       text=True, timeout=5)
        check('ro' in opts.strip().split(',') and root.is_mount() and
              root.stat().st_dev == Path(b+'2').stat().st_rdev, 'Not the read-only Mini mount')
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            report = Path(tmp) / 'likes.json'
            subprocess.run([sys.executable, ROOT / 'sync/pull_likes.py',
                            '--mount', root, '--out-json', report,
                            '--manifest', os.environ.get('MINI_MANIFEST', STATE / 'manifest.json'),
                            '--likes-baseline-dir', os.environ.get('MINI_LIKES_DIR', STATE / 'likes-baseline')], check=True, timeout=90,
                           env=dict(os.environ, TMPDIR=tmp))
            data = audit_data(root, load(report))
    finally:
        if ctl.find_mini_blk() == b:
            subprocess.run(['udisksctl', 'unmount', '-b', b+'2'], check=True, timeout=15)
    check(locate() == original, 'Device changed during audit')
    data['device'] = original
    save(out, data)
    print(data['track_count'], data['preferences_sha256'], data['pull_likes']['summary'])
    token = STATE / 'audit.json'
    token.unlink(missing_ok=True)
    save(token, data)


def compare(a, b):
    for v in (a, b):
        check(v['serial'] == ctl.MINI_SERIAL and v['track_count'] == len(v['ratings']) > 0,
              'Invalid audit')
    guards.compare_ratings({k: v[0] for k, v in a['ratings'].items()},
                           {k: v[0] for k, v in b['ratings'].items()})
    # Effective rating: the Play Counts rating when that file exists, else
    # the DB rating (Play Counts is absent right after a host sync).
    eff = lambda r: {k: (v[1] if v[1] is not None else v[0]) for k, v in r.items()}
    guards.compare_ratings(eff(a['ratings']), eff(b['ratings']))
    check(a['pull_likes'] == b['pull_likes'], 'pull_likes changed')
    check(a['preferences_sha256'] == b['preferences_sha256'], 'Preferences changed')
    print('Ratings and Likes unchanged. Preferences SHA-256',
          a['preferences_sha256'], b['preferences_sha256'])


def partition(b):
    unmounted(b)
    fd = ctl.open_device_node(b + '1', os.O_RDONLY)
    with os.fdopen(fd, 'rb', buffering=0) as f:
        os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        data = f.read(PART_SIZE + 512)
    check(len(data) == PART_SIZE, 'Wrong partition size or short read')
    return data


def boot(b):
    unmounted(b)
    for command in ('1e0000000000', '1b0000000200'):
        ctl.sg_exec(ctl.find_mini_sg(), bytes.fromhex(command))
    ejected = False

    def ready():
        nonlocal ejected
        s = state()
        if s['screen_id'] == 0x3380 and not ejected:
            ejected = True
            subprocess.run(['eject', ctl.find_mini_blk()], check=True, timeout=10)
        return s if s['screen_id'] == MAIN else None

    wait_device(ready)
    print('Main Menu', flush=True)


def write_and_boot(b, image, original):
    unmounted(b)
    check(locate() == original, 'Disk Mode generation changed')
    check(0 < len(image) <= PART_SIZE, 'Bad image length')
    # Open only the pinned, unmounted first partition. Check its identity
    # again after exclusive open, before the first byte can be written.
    fd = ctl.open_device_node(b + '1', os.O_RDWR | os.O_EXCL)
    with os.fdopen(fd, 'r+b', buffering=0) as target:
        check(ctl.find_mini_blk() == b and Path(b+'1').is_block_device() and
              os.fstat(fd).st_rdev == Path(b+'1').stat().st_rdev and
              os.lseek(fd, 0, os.SEEK_END) == PART_SIZE, 'Wrong firmware partition')
        target.seek(0x4200)
        header = target.read(40)
        check(header[:8] == b'!ATAsoso' and struct.unpack_from('<I', header, 32)[0] == 0x700b,
              'Unexpected Mini firmware directory')
        target.seek(0)
        check(target.write(image) == len(image), 'Short firmware write')
        os.fsync(fd)
    check(partition(b)[:len(image)] == image, 'Full readback mismatch')
    print('Verified', len(image), sha(image), flush=True)
    boot(disk(reboot=True))


def recovery_image():
    data = (STATE / 'release.img').read_bytes()
    meta = load(STATE / 'release.json')
    check(meta['serial'] == ctl.MINI_SERIAL and len(data) == PART_SIZE and
          sha(data) == meta['sha256'] and sha(data[:RELEASE_SIZE]) in (RELEASE, TOOLS_FW_SHA, STOCK_SHA),
          'Bad recovery partition or release hash')
    return data


def restore(dry=False):
    data = recovery_image()
    print('Restore partition SHA-256', sha(data))
    if not dry:
        b = disk()
        (STATE / 'ready.json').unlink(missing_ok=True)
        write_and_boot(b, data, locate())


def flash(path):
    image = path.read_bytes()
    check(sha(image) == TEST and TEST in (STATE / 'allowlist.sha256').read_text().splitlines(),
          'Image not approved')
    audit_file = STATE / 'audit.json'
    before = load(audit_file)
    database = os.environ.get('MINI_DATABASE_SHA256')
    check(database and before['database_sha256'] == database and before['serial'] == ctl.MINI_SERIAL,
          'Need pre-audit of the reviewed library')
    check(before['crossfade_enabled'] and not before['shuffle_enabled'],
          'Existing settings incompatible with fixed-order crossfade test')
    check(before['device'] == locate() and state()['screen_id'] == DISK,
          'Need the same Disk Mode session as the pre-audit')
    b = disk()
    data = partition(b)
    backup = STATE / 'release.img'
    if backup.exists():
        # Never replace a verified recovery partition during an XF2 upgrade.
        saved = recovery_image()
        check(data == saved or (sha(data[:len(image)]) in (STAGE1, PREVIOUS) and
                                data[len(image):] == saved[len(image):]),
              'Disk differs from backup or known XF2 installation')
    else:
        check(sha(data[:RELEASE_SIZE]) in (RELEASE, TOOLS_FW_SHA, STOCK_SHA),
              'Unknown current firmware')
        with backup.open('xb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        save(STATE / 'release.json', dict(serial=ctl.MINI_SERIAL, sha256=sha(data)))
        saved = recovery_image()
        check(saved == data, 'Backup verification failed')
    directory = os.open(STATE, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    print('Recovery partition SHA-256', sha(saved), flush=True)
    (STATE / 'ready.json').unlink(missing_ok=True)
    write_and_boot(b, image, before['device'])
    status = xf.read_status(ctl.find_mini_sg())
    check(not status['armed'] and not status['arm_req'], 'Expected fresh XF2S')
    save(STATE / 'ready.json', dict(device=locate(), audit=sha(audit_file.read_bytes()), image=TEST))


def timeout(*_):
    raise TimeoutError('Step timed out')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    sub.add_parser('locate')
    sub.add_parser('audit').add_argument('out', type=Path)
    sub.add_parser('audit-compare').add_argument('files', type=Path, nargs=2)
    sub.add_parser('flash').add_argument('image', type=Path)
    sub.add_parser('restore').add_argument('--dry-run', action='store_true')
    sub.add_parser('disk')
    sub.add_parser('boot')
    args = parser.parse_args()
    if not ctl.MINI_SERIAL:
        parser.error('Set MINI_SERIAL')
    os.umask(0o077)
    signal.signal(signal.SIGALRM, timeout)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    signal.alarm(10)
    try:
        if args.cmd == 'locate':
            print(json.dumps(locate()))
        elif args.cmd == 'audit-compare':
            compare(*map(load, args.files))
        else:
            STATE.mkdir(parents=True, exist_ok=True)
            with (STATE / 'lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                signal.alarm(300)
                if args.cmd == 'audit':
                    audit(args.out)
                elif args.cmd == 'flash':
                    flash(args.image)
                elif args.cmd == 'restore':
                    restore(args.dry_run)
                elif args.cmd == 'disk':
                    print(disk())
                elif args.cmd == 'boot':
                    boot(ctl.find_mini_blk())
    except (Exception, KeyboardInterrupt, SystemExit) as exc:
        print(f'STOP {exc}', file=sys.stderr)
        if args.cmd in ('flash', 'restore'):
            print('Verify the backup with restore --dry-run before supervised recovery.', file=sys.stderr)
        return 1
    finally:
        signal.alarm(0)
    return 0


if __name__ == '__main__':
    sys.exit(main())

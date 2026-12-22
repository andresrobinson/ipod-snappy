#!/usr/bin/env python3
"""Check a local XF2 reset image or run one supervised hang test."""
import argparse
import errno
import hashlib
from concurrent.futures import Future
from pathlib import Path
import subprocess
import sys
from threading import Thread
import time

import ipod_ctl as ctl
import mini_xf2_arm as xf
import mini_xf2_device_test as device

RECOVERY_SECONDS = 90
NODE_RETRY_SECONDS = 5.0
XF2_SHA256 = device.TEST
TYPES = {1: 'IRQ mask', 2: 'worker wait', 3: 'decoder', 4: 'USB', 0x12: 'COP sleep', 0x16: 'AAC COP publication'}
MANUAL = ('No retry. Unlock Hold, then hold Menu + Select until the Apple logo appears. '
          'For Disk Mode immediately hold Select + Play/Pause until Disk Mode appears.')


def generation():
    usb = ctl.find_mini_usb_dir()
    if usb:
        try:
            return (usb, (Path(usb) / 'devnum').read_text().strip())
        except FileNotFoundError:
            pass
    return None


def idle(sg):
    state = ctl.read_state(sg)
    return state['screen_id'] == 0x2512 and not state['tid']


def bounded(fn, seconds):
    # SG_IO error recovery can exceed its own timeout. Never replay a CDB.
    result = Future()

    def invoke():
        try:
            result.set_result(fn())
        except Exception as exc:
            result.set_exception(exc)

    Thread(target=invoke, daemon=True).start()
    return result.result(timeout=seconds)


def arm():
    original = generation()
    sg = xf.find_sg()
    status = xf.read_status(sg)
    if (not original or not idle(sg) or not status['ui_menu_up'] or
            original != generation()):
        raise RuntimeError('Need idle Main Menu with UI ready')
    if status['armed']:  # Crossfade is on, so it armed itself
        return original, sg
    ctl.sg_exec(sg, xf.vendor42(b'ARME'))
    while generation() == original:
        status = xf.read_status(sg)
        if status['armed']:
            if idle(sg) and generation() == original:
                return original, sg
            break
        if not status['arm_req']:
            raise RuntimeError(f'ARME failed, XF2S {status}')
        time.sleep(0.1)
    raise RuntimeError('Device or UI changed during ARME')


def usb_probe(sg):
    # The test deliberately blocks the next real command at 0xa7984.
    try:
        xf.read_status(sg, timeout_ms=10000)
    except (RuntimeError, OSError):
        pass  # Only a new enumeration and matching retained fault count.


def trigger(kind, original, sg):
    if generation() != original:
        raise RuntimeError('Device changed before XHNG')
    start = time.monotonic()
    ctl.sg_exec(sg, b'\xf7\x42XHNG' + bytes([kind, 0, 0, 0]))
    if kind == 0x16:
        print('Start reviewed native AAC playback on the player within 60 s.', flush=True)
    if kind == 4:
        Thread(target=usb_probe, args=(sg,), daemon=True).start()
    while (current := generation()) == original:
        time.sleep(0.05)
    print(f'USB generation changed after {time.monotonic() - start:.2f} s', flush=True)
    return start, current


def recover(kind, original, start, current, recovery_only=False):
    previous = original
    changes = 0
    booted = False
    usb_screen_seen = False
    node_retry_deadline = None
    while True:
        if not current or current == original:
            time.sleep(0.1)
            current = generation()
            continue
        if current != previous:
            changes += 1
            if changes > 3:
                raise RuntimeError('More than three USB generation changes')
            previous = current
            booted = False
            usb_screen_seen = False
            now = time.monotonic()
            node_retry_deadline = now + NODE_RETRY_SECONDS
            print(f'Re-enumerated after {now - start:.2f} s '
                  f'(generation {changes})', flush=True)
        try:
            sg = xf.find_sg()
            status = xf.read_status(sg)
            if status['armed'] or status['arm_req']:
                break
            state = ctl.read_state(sg)
            block = ctl.find_mini_blk() if state['screen_id'] == device.DISK else None
        except ctl.AmbiguousMini:
            raise
        except (RuntimeError, OSError) as exc:
            # Nodes can lag enumeration or briefly return EACCES/ENOENT during udev setup.
            # The stock loader rejects vendor reads.
            message = str(exc)
            udev_race = False
            if isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.ENOENT):
                now = time.monotonic()
                if node_retry_deadline is None:
                    node_retry_deadline = now + NODE_RETRY_SECONDS
                udev_race = now < node_retry_deadline
            pending = udev_race or message.startswith(('Missing Mini node', 'SG_IO error: status=2 '))
            if not (pending or isinstance(exc, OSError) or message.startswith(
                    ('SG_IO error:', 'iPod Mini 2G (05ac:1205) not found', 'Pinned Mini not found'))):
                raise
            latest = generation()
            if latest == current:
                if not pending:
                    raise
                time.sleep(0.1 if udev_race else 0.25)
                latest = generation()
            current = latest
            continue
        current = generation()
        if current != previous:
            continue
        if block and not booted:
            if not usb_screen_seen:
                print(f'USB screen after {time.monotonic() - start:.2f} s', flush=True)
                usb_screen_seen = True
            try:
                device.boot(block)
            except RuntimeError as exc:
                if not str(exc).startswith('SG_IO error: status=2 '):
                    raise
                time.sleep(0.25)
                current = generation()
                continue
            booted = True
        elif status['ui_menu_up'] and state['screen_id'] == device.MAIN and not state['tid']:
            fault = status.get('last_fault', 0)
            if fault != kind:
                mismatch = f'XF2S fault {fault}, expected {kind}'
                if not recovery_only:
                    raise RuntimeError(mismatch)
                print(f'WARNING recovery only: {mismatch}', file=sys.stderr)
            print(f'PASS unarmed Main after {time.monotonic() - start:.2f} s, '
                  f'XF2S fault {fault:#x}')
            return
        time.sleep(0.25)
        current = generation()
    raise RuntimeError('Unexpected authorization after reset')


def inject(kind, original, sg, recovery_only=False):
    # Keep a separate bound on XHNG and the first disconnect. Never replay XHNG.
    start, current = bounded(lambda: trigger(kind, original, sg), 60)
    bounded(lambda: recover(kind, original, start, current, recovery_only), RECOVERY_SECONDS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--recovery-only', action='store_true',
                        help='Warn on a cause mismatch for pre-fix images')
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--check-image', type=Path, metavar='FILE',
                        help='Verify the experimental image offline and exit without USB access')
    action.add_argument('kind', nargs='?', type=lambda value: int(value, 0), choices=TYPES,
                        help='1 IRQ mask, 2 worker, 3 decoder, 4 USB, 0x12 COP sleep, 0x16 armed AAC publication')
    args = parser.parse_args()
    if args.check_image is not None:
        with args.check_image.open('rb') as image:
            digest = hashlib.file_digest(image, 'sha256').hexdigest()
        if digest != XF2_SHA256:
            parser.error(f'XF2 image SHA-256 mismatch ({digest})')
        print(f'XF2 image SHA-256 matches {digest}')
        return 0
    kind = args.kind
    try:
        original, sg = bounded(arm, 10)
        print(f'Armed. Injecting {TYPES[kind]} once. Recovery timeout {RECOVERY_SECONDS} s after reset.', flush=True)
        inject(kind, original, sg, args.recovery_only)
    except (OSError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        print(f'FAIL {str(exc) or type(exc).__name__}. {MANUAL}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

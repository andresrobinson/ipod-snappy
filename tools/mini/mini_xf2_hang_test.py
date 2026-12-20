#!/usr/bin/env python3
"""Check a local XF2 reset image or run one supervised hang test."""
import argparse
import hashlib
from concurrent.futures import Future
from pathlib import Path
import sys
from threading import Thread
import time

import ipod_ctl as ctl
import mini_xf2_arm as xf

XF2_SHA256 = '37b14d08cd1f7daf08aad43aed459b3255ed8e8ccba6cc99d513c191b04a2ff2'
TYPES = {1: 'IRQ mask', 2: 'worker wait', 3: 'decoder', 4: 'USB', 0x12: 'COP sleep'}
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
            status['armed'] or status['arm_req'] or original != generation()):
        raise RuntimeError('Need unarmed, idle Main Menu with UI ready')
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


def inject(kind, original, sg):
    if generation() != original:
        raise RuntimeError('Device changed before XHNG')
    start = time.monotonic()
    ctl.sg_exec(sg, b'\xf7\x42XHNG' + bytes([kind, 0, 0, 0]))
    if kind == 4:
        Thread(target=usb_probe, args=(sg,), daemon=True).start()
    lost = None
    while True:
        current = generation()
        if current != original and lost is None:
            lost = time.monotonic() - start
            print(f'USB generation changed after {lost:.2f} s', flush=True)
        if current and current != original:
            break
        time.sleep(0.05)
    print(f'Re-enumerated after {time.monotonic() - start:.2f} s', flush=True)
    # Wait for the new SG node, then poll successful status reads for UI readiness.
    while generation() == current:
        try:
            new_sg = xf.find_sg()
        except ctl.AmbiguousMini:
            raise
        except RuntimeError as exc:
            if 'Missing Mini node' not in str(exc):
                raise
        else:
            break
        time.sleep(0.1)
    else:
        raise RuntimeError('Lost new USB generation')
    while generation() == current:
        status = xf.read_status(new_sg)
        if status['armed'] or status['arm_req']:
            raise RuntimeError('Unexpected authorization after reset')
        if status['ui_menu_up'] and idle(new_sg) and generation() == current:
            fault = status.get('last_fault')
            if fault != kind:
                raise RuntimeError(f'XF2S fault {fault}, expected {kind}')
            print(f'PASS unarmed Main after {time.monotonic() - start:.2f} s, '
                  f'XF2S fault {fault:#x} (field {128 | fault << 1:#04x})')
            return
        time.sleep(0.25)
    raise RuntimeError('Device changed during recovery')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--check-image', type=Path, metavar='FILE',
                        help='Verify the experimental image offline and exit without USB access')
    action.add_argument('kind', nargs='?', type=lambda value: int(value, 0), choices=TYPES,
                        help='1 IRQ mask, 2 worker, 3 decoder, 4 USB, 0x12 COP sleep')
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
        print(f'Armed. Injecting {TYPES[kind]} once. Recovery timeout 60 s.', flush=True)
        bounded(lambda: inject(kind, original, sg), 60)
    except (OSError, RuntimeError, KeyboardInterrupt) as exc:
        print(f'FAIL {str(exc) or type(exc).__name__}. {MANUAL}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

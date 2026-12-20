#!/usr/bin/env python3
"""Check test-image Albums against a host copy. Only --capture enables device I/O."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
MAIN, ALBUMS, IDLE, NONE = 0x5e1e, 0x6382, 0x6400, 0xffffffff
SIDE = 54
RULE = (222, 222, 222)  # RGB565 0xdefb, decoded by safe_screenshot
CROP = (0, 24, 64, 240)


def host_library(out):
    if sys.byteorder != 'little':
        raise ValueError('requires a little-endian host')
    with tempfile.TemporaryDirectory(dir=out) as build:
        so = Path(build) / 'album.so'
        subprocess.run(['cc', '-shared', '-fPIC', '-O2', '-fno-strict-aliasing',
                        ROOT / 'tools/video/album_cover_host.c', '-o', so],
                       env=dict(os.environ, TMPDIR=build), check=True)
        lib = ctypes.CDLL(str(so))
    lib.start_library.restype = lib.track.restype = lib.reduce_cover.restype = None
    assert lib.cover_side() == SIDE
    lib.start_library()
    return lib


def u32(data, pos):
    return struct.unpack_from('<I', data, pos)[0]


def records(data, parent, tag, count):
    p = parent + u32(data, parent+4)
    for _ in range(count):
        length = u32(data, p+8)
        if data[p:p+4] != tag or not 12 <= u32(data, p+4) <= length <= len(data)-p:
            raise ValueError(f'invalid {tag!r} at {p}')
        yield p
        p += length


def entries(data, kind, tag):
    for p in records(data, 0, b'mhsd', u32(data, 20)):
        if u32(data, p+12) == 1:
            q = p + u32(data, p+4)
            if data[q:q+4] != kind:
                raise ValueError('wrong database index')
            yield from records(data, q, tag, u32(data, q+8))
            return
    raise ValueError('missing database index')


def artwork(data):
    index = {}
    for p in entries(data, b'mhli', b'mhii'):
        dbid = data[p+20:p+28]
        if not u32(data, p+16):
            continue
        if dbid in index:
            raise ValueError('duplicate artwork DBID')
        index[dbid] = None
        for q in records(data, p, b'mhod', u32(data, p+12)):
            h = q + u32(data, q+4)
            if data[h:h+4] != b'mhni' or u32(data, h+16) != 1028:
                continue
            offset, size = struct.unpack_from('<II', data, h+20)
            name = next(records(data, h, b'mhod', 1))
            filename = data[name+36:name+36+u32(data, name+24)].decode('utf-16le')
            if (not re.fullmatch(r':F1028_\d+\.ithmb', filename) or
                    size != 20000 or offset % size or index[dbid] is not None):
                raise ValueError('unsupported F1028 representation')
            index[dbid] = filename[1:], offset
    return index


def expected(base, out):
    lib = host_library(out)
    art = base / 'Artwork'
    index = artwork((art / 'ArtworkDB').read_bytes())
    db = base / 'iTunes/iTunesDB'
    data = (db if db.exists() else base / 'iTunesDB').read_bytes()
    strings, titles, tracks = {}, {}, {}

    def intern(artist, value):
        if not value:
            return 0
        key = artist, value
        if key not in strings:
            off = lib.add_string(artist, value, len(value))
            if off < 0:
                raise ValueError('host string pool limit')
            strings[key] = off
        return strings[key]

    for i, p in enumerate(entries(data, b'mhlt', b'mhit')):
        if i >= 24000:
            raise ValueError('host track limit')
        fields = {}
        for q in records(data, p, b'mhod', u32(data, p+12)):
            typ = u32(data, q+12)
            if typ in (3, 4, 22):
                fields[typ] = data[q+40:q+40+u32(data, q+28)]
        album = intern(0, fields[3])
        titles[album] = fields[3].decode('utf-16le')
        comp = bool(data[p+30])
        artist = intern(1, fields.get(22) or (None if comp else fields.get(4)))
        lib.track(album, artist, comp)
        rank = (u32(data, p+92) & 65535, u32(data, p+44) & 65535)
        tracks.setdefault(album, []).append((comp, artist, rank, data[p+112:p+120]))

    pairs = (ctypes.c_uint32 * 4096)()
    count = lib.sorted_rows(pairs)
    if not 4 <= count <= len(pairs)//2:
        raise ValueError(f'expected 4 to 2048 albums, got {count}')
    rows = []
    images = []
    for i in range(count):
        album, split = pairs[2*i:2*i+2]
        candidates = tracks[album]
        compilation = any(t[0] for t in candidates) and split == NONE
        eligible = [t for t in candidates if t[0] == compilation and
                    (split == NONE or t[1] == split) and t[3] in index]
        if not eligible:
            raise ValueError(f'no artwork for {titles[album]}')
        dbid = min(eligible, key=lambda t: t[2])[3]
        if not index[dbid]:
            raise ValueError(f'missing F1028 for {titles[album]}')
        filename, offset = index[dbid]
        with (art / filename).open('rb') as f:
            f.seek(offset)
            payload = f.read(20000)
        if len(payload) != 20000:
            raise ValueError('short ithmb read')
        dst = (ctypes.c_uint16 * (SIDE*SIDE))()
        lib.reduce_cover(payload, dst)
        pixels = np.ctypeslib.as_array(dst).reshape(SIDE, SIDE)
        images.append(np.stack([((pixels >> shift) & mask)*255//mask
                                for shift, mask in ((11, 31), (5, 63), (0, 31))], -1))
        rows.append(dict(album=titles[album], dbid=dbid[::-1].hex(), file=filename, offset=offset))
    return rows, np.array(images, dtype=np.int16)


def split_page(image):
    if image.size == (320, 240):
        image = image.crop(CROP)
    if image.size != (64, 216):
        raise ValueError('expected 64x216 crop or 320x240 screenshot')
    page = np.array(image.convert('RGB'), dtype=np.int16)
    bands = page.reshape(4, SIDE, 64, 3)
    margin = bands[:, :, SIDE:64]
    blue = (margin[..., 2] - margin[..., 0] > 70).mean((1, 2))
    selected, = np.flatnonzero(blue > .95)
    for slot in range(3):
        rule = (margin[slot, -1] == RULE).all(axis=1)
        if slot == selected:
            if rule.any():
                raise ValueError('divider on highlight')
        elif not rule.all():
            raise ValueError(f'missing divider below slot {slot}')
    return bands[:, :, :SIDE], margin, int(selected)


def compare(actual, margin, index, images):
    scores = np.abs(images - actual).sum((1, 2, 3))
    best = np.flatnonzero(scores == scores.min()).tolist()
    if index is not None:
        reference = images[index]
    else:
        # All has only the native dithered background, selected or white.
        reference = np.repeat(np.rint(margin.mean(1, keepdims=True)), SIDE, axis=1)
    err = actual - reference
    mae = float(np.abs(err).mean())
    # Mean error of horizontal and vertical RGB first differences.
    edge = float(np.mean([np.abs(np.diff(err, axis=k)).mean() for k in (0, 1)]))
    different = index not in best if index is not None else scores.min() <= np.abs(err).sum()
    ok = not different and ((mae == edge == 0) if index is not None else
                            (mae < 5 and edge < 8 and np.abs(err).max() <= 20))
    return dict(mae=mae, edge_mae=edge, best_rows=best if index is not None or different else [None],
                best_mae=float(scores.min()/actual.size) if index is not None or different else mae,
                different_best=bool(different), result='PASS' if ok else 'FAIL'), reference


def live_pages(out, albums_row, count):
    if not __debug__:
        raise RuntimeError("UI guards require Python assertions")
    if not __debug__:
        raise RuntimeError('common.py guards require assertions')
    from tools.video import safe_screenshot as shot, read_ui_snapshot as snapshot
    from tools.video import common as ui

    # common.main can dismiss popups. Reject them at the raw snapshot boundary,
    # including every intermediate poll inside common.row/back/choose.
    class Charging(Exception):
        pass

    def guarded_read(ip):
        s = snapshot.read_snapshot(ip)
        if s['popup_flags']:
            raise RuntimeError(('popup', s))
        if s['menu_id'] == IDLE:
            if s['stable'] and not s['slide'] and not s['dispatch_depth']:
                raise Charging
            return s
        if s['menu_id'] not in allowed or s['np_mode'] != NONE:
            raise RuntimeError(('unexpected screen', s))
        if s['stable'] and not s['slide'] and not s['dispatch_depth']:
            if s['duration_us'] >= 50000:
                # Snapshot assembled during a slow page redraw. Treat it as unstable; callers poll again.
                return dict(s, stable=0)
            ui.validate_snapshot(s, menu=s['menu_id'])
        return s

    class Guarded:
        deadline = None

        def cdb(self, data):
            if self.deadline and time.monotonic() >= self.deadline:
                raise TimeoutError('crop exceeded charging safety budget')
            if data[:3] != b'\xf7\x42K' or data[5] != ord('Y'):
                raise RuntimeError('refused transport')
            # K/Y reads are idempotent. Rare SG_IO host errors (h=7) on the
            # device can interrupt a walk.
            # retry those; autosense replies (host_status 0) pass through.
            for attempt in range(4):
                try:
                    return device.cdb(data)
                except Exception as exc:
                    if not getattr(exc, 'host_status', 0) or attempt == 3:
                        raise
                    time.sleep(.05)

        def key(self, code, hold_ms=80):
            nonlocal activity
            s = ui.state(self)
            if hold_ms != 80 or not (code == ui.KEY_MENU or
                    (code == ui.KEY_SELECT and s['menu_id'] == MAIN and
                     s['selected_row'] == albums_row and s['backlight'])):
                raise RuntimeError(('unsafe key', s))
            activity = time.monotonic()
            device.key(code)

        def scroll(self, delta, pause):
            if len(allowed) != 1:
                raise RuntimeError('wheel outside row navigation')
            ui.validate_snapshot(ui.state(self), menu=next(iter(allowed)))
            device.scroll(delta, pause=pause)

    def lock_file(path, mode):
        # flock works on read-only descriptors on the local Linux filesystem.
        try:
            return open(path, 'rb')
        except FileNotFoundError:
            return (out.parent / '.album-ui.lock').open('a')

    shot.video_usb_dir()
    with (patch.object(ui, 'B', out), patch.object(ui, 'read_snapshot', guarded_read),
          patch.object(snapshot, 'open', lock_file, create=True),
          patch.object(shot, 'open', lock_file, create=True), ui.IPod() as device):
        ip = Guarded()
        allowed = {MAIN, ALBUMS}
        activity = 0
        target = first_missing = page = wakes = 0
        wheel_resets = False
        entering = True
        while first_missing < count:
            try:
                if entering:
                    ui.main(ip)
                    allowed = {MAIN}
                    ui.row(ip, albums_row)
                    allowed = {MAIN, ALBUMS}
                    ui.choose(ip, albums_row)
                    allowed = {ALBUMS}
                    ui.validate_snapshot(ui.state(ip), menu=ALBUMS)
                    entering = False
                allowed = {ALBUMS}
                ui.row(ip, target)
                time.sleep(2)
                before = ui.validate_snapshot(ui.state(ip), menu=ALBUMS, row=target)
                # Synthetic wheel motion may not reset the charging timer.
                # Never start a third read late in the same idle interval.
                if time.monotonic() - activity > 35 and wheel_resets:
                    # Proven on this device: wheel input resets the idle timer.
                    # Nudge one row and back, then re-check the selection.
                    ip.scroll(32, pause=.4); ip.scroll(-32, pause=.4); time.sleep(1)
                    activity = time.monotonic()
                    ui.row(ip, target); time.sleep(1)
                    before = ui.validate_snapshot(ui.state(ip), menu=ALBUMS, row=target)
                elif time.monotonic() - activity > 35:
                    while time.monotonic() - activity < 110:
                        time.sleep(2)
                        ui.state(ip)
                    # No charging screen: synthetic wheel input reset the idle
                    # timer after all. Switch to nudging.
                    wheel_resets = True
                    activity = time.monotonic()
                    continue
                ip.deadline = activity + 55
                try:
                    image = shot.capture(ip, CROP)
                finally:
                    ip.deadline = None
                after = ui.validate_snapshot(ui.state(ip), menu=ALBUMS, row=target)
                if before['selected_row'] != after['selected_row']:
                    raise RuntimeError('selection changed during read')
                _, _, slot = split_page(image)
                top = after['selected_row'] - slot
                if not 0 <= top <= count-4:
                    raise RuntimeError('invalid viewport')
                name = f'page-{page:03d}'
                image.save(out / (name+'.png'))
                yield name, image, target, list(range(top, top+4))
                page += 1
                if top > first_missing:
                    target = first_missing
                else:
                    first_missing = top + 4
                    target = min(count-1, first_missing + slot)
                if page > count:
                    raise RuntimeError('page progress limit')
            except Charging:
                wakes += 1
                if wakes > 2 * (page + 1):
                    raise RuntimeError('charging wake progress limit')
                s = snapshot.read_snapshot(ip)
                if s['popup_flags'] or s['menu_id'] != IDLE or not s['stable'] or s['slide'] or s['dispatch_depth']:
                    raise RuntimeError(('unsafe wake', s))
                activity = time.monotonic()
                device.key(ui.KEY_MENU)
                time.sleep(1.5)
                allowed = {MAIN, ALBUMS}
                entering = ui.state(ip)['menu_id'] == MAIN


def sheet(out, failures):
    canvas = Image.new('RGB', (800, 86*max(1, (len(failures)+4)//5)), 'white')
    draw = ImageDraw.Draw(canvas)
    if not failures:
        draw.text((8, 8), 'No failed comparisons', fill='black')
    for n, (record, ref, actual) in enumerate(failures):
        x, y = 160*(n % 5), 86*(n//5)
        draw.text((x, y), f"{record['source']} #{record['index']}", fill='black')
        for dx, pixels in [(0, ref), (55, actual)]:
            canvas.paste(Image.fromarray(pixels.astype('uint8')), (x+dx, y+15))
        draw.text((x, y+70), 'expected  actual', fill='black')
    canvas.save(out / 'failures.png')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('control', type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--albums-row', type=int, default=10)
    parser.add_argument('--capture', action='store_true', required=True)
    args = parser.parse_args()
    out = args.out.resolve()
    if not out.is_relative_to(ROOT / "local"):
        parser.error("Use a fresh directory under local")
    if args.albums_row < 0:
        parser.error('invalid Albums row')
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error('use a fresh output directory')
    rows, images = expected(args.control, out)
    pages = live_pages(out, args.albums_row, len(rows))
    records, failures, seen = [], [], set()
    report = dict(complete=False, mode='capture',
                  expected=rows, comparisons=records)
    path = out / 'report.json'
    try:
        for name, image, selected, indices in pages:
            covers, margins, slot = split_page(image)
            if indices[slot] != selected:
                raise ValueError('selected row mismatch')
            for j, index in enumerate(indices):
                score, reference = compare(covers[j], margins[j], index, images)
                record = dict(source=name, index=index, selected_row=selected,
                              slot=j, album='All' if index is None else rows[index]['album'], **score)
                records.append(record)
                if index is not None:
                    seen.add(index)
                if score['result'] == 'FAIL':
                    failures.append((record, reference, covers[j]))
                print(f"{name} {str(index):>3} {record['album']} MAE={score['mae']:.3f} "
                      f"edge={score['edge_mae']:.3f} best={score['best_rows']} {score['result']}", flush=True)
            path.write_text(json.dumps(report, indent=2))
        report['complete'] = len(seen) == len(rows)
    finally:
        report.update(failures=len(failures), unique_rows=len(seen))
        path.write_text(json.dumps(report, indent=2)+'\n')
        sheet(out, failures)
    return int(bool(failures) or not report['complete'])


if __name__ == '__main__':
    sys.exit(main())

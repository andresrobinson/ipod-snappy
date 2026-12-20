#!/usr/bin/env python3
"""Guarded visual sweep for the album-row test image."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import signal
import sys
import time
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.video import safe_screenshot as shot, read_ui_snapshot as snapshot
from tools.video import common as ui

MAIN, MUSIC, LISTS, ARTISTS, ALBUMS = 0x5e1e, 0x5f78, 0x6387, 0x6385, 0x6382
SONGS, GENRES, SETTINGS, NP, CHARGE = 0x6381, 0x6386, 0x6016, 0xfea8, 0x6400
NONE = 0xffffffff
CHILDREN = {
    MAIN: {0: MUSIC, 1: NP, 2: ALBUMS, 3: SONGS, 4: SONGS, 5: LISTS,
           6: SONGS, 7: LISTS, 8: SONGS, 10: ALBUMS, 11: SETTINGS, 12: NP},
    MUSIC: dict(enumerate((LISTS, ARTISTS, ALBUMS, SONGS, SONGS, GENRES))),
    ARTISTS: {3: ALBUMS}, LISTS: {0: SONGS},
}
# (label, Select path from Main, cursor). Main has nine visible rows.
LAST_ALBUM = 600  # Synthetic test layout. The CLI requires the actual count.
SCREENS = [
    ('main-top', (), 0), ('main-end', (), 11),
    ('music', (0,), 0),
    *((name, (0, i), 0) for i, name in enumerate(
        ('playlists', 'artists', 'music-albums', 'songs', 'liked', 'genres'))),
    ('artist-albums', (0, 1, 3), 0), ('recently-added', (2,), 0),
    ('albums-top', (10,), 0), ('albums-middle', (10,), 300),
    ('albums-end', (10,), 600),
    ('on-repeat', (3,), 0), ('repeat-rewind', (4,), 0),
    ('top-songs', (5,), 0), ('top-year', (5, 0), 0),
    ('time-capsule', (6,), 0), ('daily-mixes', (7,), 0),
    ('daily-mix', (7, 0), 0), ('deep-cuts', (8,), 0),
    ('settings', (11,), None),
]


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


@contextmanager
def deadline(seconds):
    def expired(*_):
        raise TimeoutError(f'step exceeded {seconds}s')
    old = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


class Redirect(Exception):
    """Observed an automatic transition. Discard the in-flight operation."""


def identity(s):
    return tuple(s[k] for k in ('menu_id', 'focus_id', 'controller_screen_id',
                                'np_mode', 'selected_row'))


def validate(s):
    m = s['menu_id']
    require(not (s['popup_flags'] or s['scrub_visible'] or s['focus_id'] == 0x63c4
                 or s['np_mode'] not in (NONE, 1) or s.get('user_input')), ('blocked', s))
    if not s['stable'] or s['slide'] or s['dispatch_depth']:
        return
    ui.validate_snapshot(s)
    if m == NP:
        ui.validate_snapshot(s, mode=1)
        require((s['focus_id'], s['controller_screen_id']) == (0x5fce, 0x4252), s)
    elif m == CHARGE:
        require(s['np_mode'] == NONE and s['focus_id'] == 0x5fd1, s)
    else:
        require(m in (MAIN, MUSIC, ARTISTS, LISTS, SONGS, GENRES, ALBUMS, SETTINGS)
                and s['selected_row'] != NONE and s['np_mode'] == NONE, s)
        if (m, s['focus_id'], s['controller_screen_id']) != (SONGS, 0x5fa3, 0x4112):
            ui.validate_snapshot(s, menu=m)


class Guard:
    """One authorized operation at a time, including calls inside common.py."""
    def __init__(self, device):
        self.device = device
        self.last = self.pending = self.select = self.wheel = None
        self.allow_back = self.allow_play = self.active = False
        self.wheel_until = 0.0
        self.delta = 0
        self.np_parent = MAIN

    def cdb(self, data):
        require(len(data) == 10 and data[:3] == b'\xf7\x42K' and data[5:] == b'Y'+bytes(4),
                'only K/Y reads permitted')
        for attempt in range(4):
            try:
                return self.device.cdb(data)
            except Exception as exc:
                if not getattr(exc, 'host_status', 0) or attempt == 3:
                    raise
                time.sleep(.05)

    def read(self, ip):
        s = snapshot.read_snapshot(ip)
        validate(s)
        if not s['stable'] or s['slide'] or s['dispatch_depth']:
            return s
        before, after = self.last, identity(s)
        m = after[0]
        if before and before != after:
            if m == NP and self.active and self.pending != NP and before[0] not in (CHARGE, NP):
                self.np_parent = before[0]
                self.last, self.pending = after, None
                raise Redirect
            if m == CHARGE:
                self.last, self.pending = after, None
                raise Redirect
            late = (self.pending is None and time.monotonic() < self.wheel_until and
                    after[:-1] == before[:-1] and (after[-1]-before[-1])*self.delta > 0)
            if late:
                pass  # wheel scroll still settling
            elif self.pending == 'wheel':
                change = after[-1] - before[-1]
                require(after[:-1] == before[:-1] and change*self.delta > 0 and
                        abs(change) <= 5, ('unexpected wheel movement', before, after))
            elif self.pending == 'back':
                require(m in self.parents, ('unexpected Back', before, after))
            else:
                require(self.pending == m, ('unexpected input', before, after))
        # A Select (especially Shuffle Liked) can publish the source
        # for several more samples. Never resend it.
        if before != after or self.pending in ('wheel', 'back'):
            self.pending = None
        self.last = after
        return s

    def key(self, code, hold_ms=80):
        require(hold_ms == 80 and self.pending is None, 'unsafe key')
        s = ui.state(self)
        m, r = s['menu_id'], s['selected_row']
        if code == ui.KEY_MENU:
            require(self.allow_back, 'unexpected Menu')
            self.parents = {MAIN: {MAIN}, MUSIC: {MAIN}, SETTINGS: {MAIN}, NP: {MAIN, self.np_parent},
                            ARTISTS: {MUSIC}, GENRES: {MUSIC}, LISTS: {MUSIC, MAIN},
                            ALBUMS: {MAIN, MUSIC, ARTISTS}, SONGS: {MUSIC, MAIN, LISTS},
                            CHARGE: {MAIN, MUSIC, LISTS, ARTISTS, ALBUMS, SONGS,
                                     GENRES, SETTINGS, NP}}[m]
            self.pending = 'back'
        elif code == ui.KEY_SELECT:
            require(self.select == (m, r) and s['backlight'] and
                    r in CHILDREN.get(m, {}) and (m != MAIN or r != 12 or self.active),
                    ('unsafe Select', s))
            self.select = None
            self.pending = CHILDREN[m][r]
            if self.pending == NP:
                self.np_parent = MAIN
        else:
            require(code == ui.KEY_PLAY and self.allow_play and m == NP and
                    self.active and s['backlight'], ('unsafe Play', s))
            self.allow_play = False
        self.device.key(code, hold_ms=hold_ms)

    def scroll(self, delta, pause):
        s = ui.state(self)
        require(s['menu_id'] == self.wheel and self.wheel not in (NP, SETTINGS, CHARGE)
                and s['np_mode'] == NONE and 0 < abs(delta) <= 127, ('unsafe wheel', s))
        self.pending, self.delta = 'wheel', delta
        self.wheel_until = time.monotonic() + 1.5
        self.device.scroll(delta, pause=pause)

    def main(self):
        self.allow_back = True
        try:
            return ui.main(self)
        finally:
            self.allow_back = False

    def move(self, menu, target):
        require(ui.state(self)['menu_id'] == menu, 'lost menu')
        self.wheel = menu
        try:
            ui.row(self, target)
            time.sleep(.35)
            s = ui.state(self)
            require((s['menu_id'], s['selected_row']) == (menu, target), 'cursor drift')
            return s
        finally:
            self.wheel = None

    def route(self, path, cursor=None):
        s = self.main()
        for r in path:
            m = s['menu_id']
            dest = CHILDREN[m][r]
            self.move(m, r)
            self.select = (m, r)
            try:
                s = ui.choose(self, r)
            finally:
                self.select = None
            until = time.monotonic() + 8
            while s['menu_id'] == m and time.monotonic() < until:
                time.sleep(.25)
                s = ui.state(self)
            require(s['menu_id'] == dest, ('wrong destination', dest, s))
        if cursor is not None:
            s = self.move(s['menu_id'], cursor)
            if (not path and cursor in (11, 12)) or (path == (10,) and cursor == LAST_ALBUM):
                # Confirm the assumed last row really is the end.
                self.wheel = s['menu_id']
                try:
                    self.scroll(127, pause=.6)
                    require(identity(ui.state(self)) == identity(s), 'unexpected list length')
                finally:
                    self.wheel = None
        return s

    def icon(self):
        # Same blue triangle / separated pause bars as burst_stress.detect_play_icon.
        a = np.asarray(shot.capture(self, (6, 4, 20, 17)), dtype=int)
        ui.state(self)  # detect a redirect during the icon read
        blue = (a[:, :, 2]-a[:, :, 0] > 50) & (a[:, :, 2] > 120)
        x = np.flatnonzero(blue.any(axis=0))
        if blue.sum() < 12:
            return 'idle'
        return 'playing' if blue[:, (x[0]+x[-1])//2].any() else 'paused'

    def toggle(self, want):
        s = ui.state(self)
        if s['menu_id'] != NP or not s['backlight']:
            self.route((12,))
        require(self.icon() == ('playing' if want == 'paused' else 'paused'),
                'unexpected playback change')
        self.allow_play = True
        try:
            ui.key(self, ui.KEY_PLAY)
        finally:
            self.allow_play = False
        # The icon redraws a few frames after the key.
        end = time.monotonic() + 3
        while self.icon() != want:
            require(time.monotonic() < end, 'Play did not toggle')
            time.sleep(.3)


def highlight(image, menu):
    """Return selected text bounds and short, static alternatives on this page."""
    h, left = (54, 64) if menu == ALBUMS else (24, 5)
    rows = np.asarray(image, dtype=int)[24:].reshape(-1, h, 320, 3)
    gutter = rows[:, :, left-4:left]
    selected = np.flatnonzero((gutter[..., 2]-gutter[..., 0] > 70).mean((1, 2)) > .75)
    require(len(selected) == 1, 'missing or multiple highlights')
    slot = int(selected[0])
    y = 24 + slot*h
    # Unselected rows with blank rightmost text region have neither a
    # truncated title nor ellipsis. Exclude the disclosure arrow and rail.
    options = []
    for i, band in enumerate(rows):
        if i == slot:
            continue
        ink = band[3:-3, left:287, 0] < 175
        if ink.any() and not ink[:, 225-left:].any():
            options.append(i-slot)
    return (left, y+2, 290, y+h-2), options


def moving_text(ip, image, box):
    # A moving title changes individual glyph pixels between scan passes.
    # Sample separated lines, including the second album line.
    x, y, end, bottom = box
    for offset in ((12, 17, 34, 39) if bottom-y > 30 else (7, 11, 14)):
        line = (x, y+offset, end, y+offset+1)
        a = np.asarray(image.crop(line), dtype=int)
        b = np.asarray(shot.capture(ip, line), dtype=int)
        if (np.abs(a-b).max(axis=2) > 45).sum() >= 4:
            return True
    return False


def compare(image, reference, masks, output):
    with Image.open(reference) as ref:
        require(ref.size == image.size, 'baseline dimensions differ')
        changed = (np.asarray(image) != np.asarray(ref.convert('RGB'))).any(axis=2)
    valid = np.ones(changed.shape, dtype=bool)
    for x, y, right, bottom in masks:
        valid[y:bottom, x:right] = False
    diff = np.zeros((*changed.shape, 3), dtype=np.uint8)
    diff[changed & ~valid] = (90, 110, 150)
    diff[changed & valid] = (255, 60, 30)
    Image.fromarray(diff).save(output)
    pct = 100*float(changed[valid].mean())
    return dict(raw_percent=100*float(changed.mean()), changed_percent=pct,
                flagged=pct > .5, diff=output.name)


class Sweep:
    def __init__(self, ip, out, baseline):
        self.ip, self.out, self.baseline = ip, out, baseline
        self.entries = []
        self.status = 'idle'

    def save(self, complete=False):
        data = dict(complete=complete, screens=self.entries)
        (self.out/'manifest.json').write_text(json.dumps(data, indent=2)+'\n')
        if not self.entries:
            return
        sheet = Image.new('RGB', (4*250, 211*((len(self.entries)+3)//4)), '#182027')
        draw = ImageDraw.Draw(sheet)
        for i, e in enumerate(self.entries):
            x, y = i % 4 * 250+5, i // 4 * 211
            with Image.open(self.out/e['file']) as im:
                sheet.paste(im.resize((240, 180), Image.Resampling.LANCZOS), (x, y+24))
            label = e['file'][:-4] + (' *' if e['torn_marquee'] else '')
            draw.text((x, y+5), label, fill='orange' if e.get('flagged') else 'white')
        sheet.save(self.out/'contact-sheet.png')

    def navigate(self, path, cursor):
        for _ in range(4):
            try:
                with deadline(300):
                    return self.ip.route(path, cursor)
            except Redirect:
                continue
        raise RuntimeError('repeated automatic redirects')

    def playback(self, want):
        for _ in range(3):
            try:
                with deadline(35):
                    self.ip.toggle(want)
                self.status = want
                return
            except Redirect:
                continue
        raise RuntimeError('playback redirects')

    def frame(self, path, cursor, origin):
        ip = self.ip
        image = Image.new('RGB', (320, 240))
        # Discard a strip spanning a screen change. Resume only on a
        # verified return to the same selection.
        for y in range(0, 240, 24):
            for _ in range(3):
                try:
                    with deadline(25):
                        require(identity(ui.state(ip)) == identity(origin), 'view changed')
                        require(ip.icon() == self.status, 'playback changed')
                        band = shot.capture(ip, (0, y, 320, y+24))
                        require(identity(ui.state(ip)) == identity(origin), 'view changed')
                    image.paste(band, (0, y))
                    break
                except Redirect:
                    if ip.last[0] == CHARGE:
                        with deadline(20):
                            ip.allow_back = True
                            try:
                                for wake in range(3):
                                    restored = ui.back(ip)
                                    if restored['menu_id'] != CHARGE:
                                        break
                            finally:
                                ip.allow_back = False
                    else:
                        restored = self.navigate(path, cursor)
                    require(identity(restored) == identity(origin), 'failed to restore view')
            else:
                raise RuntimeError('strip retry limit')
        return image

    def record(self, name, path, cursor, origin, live_visit=None):
        print(name, flush=True)
        ip = self.ip
        attempts = []
        m = origin['menu_id']
        track_changes = 0
        for _ in range(4):
            start = time.time()
            image = self.frame(path, cursor, origin)
            masks = []
            with deadline(15):
                if m == NP:
                    masks = [(161, 48, 320, 115), (10, 195, 310, 240)]
                    # Reject a song boundary through the live framebuffer.
                    sample = (16, 70, 150, 72)
                    if image.crop(sample).tobytes() != shot.capture(ip, sample).tobytes():
                        track_changes += 1
                        continue
                elif m not in (MAIN, SETTINGS, MUSIC):
                    box, offsets = highlight(image, m)
                    if moving_text(ip, image, box):
                        attempts.append(origin['selected_row'])
                        options = [cursor+d for d in offsets if cursor+d not in attempts]
                        require(options, 'no short title on page')
                        cursor = min(options, key=lambda r: abs(r-cursor))
                        origin = ip.move(m, cursor)
                        continue
                require(ip.icon() == self.status, 'playback changed during capture')
                require(identity(ui.state(ip)) == identity(origin), 'capture drift')
            break
        else:
            raise RuntimeError('unstable image retry limit')
        file = name+'.png'
        image.save(self.out/file)
        entry = dict(file=file, menu_id=m, row=origin['selected_row'], time=start,
                     seconds=time.time()-start, playing=self.status == 'playing',
                     playback=self.status, torn_marquee=attempts, masks=masks,
                     track_recaptures=track_changes)
        if live_visit:
            entry['playing_visit'] = live_visit
        if self.baseline:
            entry.update(compare(image, self.baseline/file, masks, self.out/(name+'-diff.png')))
        self.entries.append(entry)
        self.save()

    def run(self):
        with deadline(10):
            first = ui.state(self.ip)
            require(first['menu_id'] in (MAIN, CHARGE), 'start at Main')
        self.navigate((), 0)
        with deadline(10):
            require(self.ip.icon() == 'idle', 'start stopped with no queue')
        for phase in ('idle', 'liked'):
            for name, path, row in SCREENS:
                live_visit = None
                if phase == 'liked':
                    if name == 'main-end':
                        row = 12
                    self.playback('playing')
                    view = self.navigate(path, row)
                    with deadline(10):
                        require(self.ip.icon() == 'playing', 'lost playback')
                        live_visit = dict(menu_id=view['menu_id'], row=view['selected_row'],
                                          time=time.time(), playing=True)
                    # Play on a list can launch its selection. Pause only on
                    # normal NP, then return to the same requested menu.
                    self.playback('paused')
                origin = self.navigate(path, row)
                self.record(phase+'-'+name, path, row, origin, live_visit)
            if phase == 'idle':
                self.navigate((1,), None)
                self.ip.active = True
                self.status = 'playing'
                with deadline(12):
                    time.sleep(3)
                    require(self.ip.icon() == 'playing', 'Shuffle Liked failed')
                    s = ui.state(self.ip)
                    require(s['menu_id'] == NP and
                            s['star_pixels_matching'] == s['star_pixels_expected'] == 430,
                            'missing Liked stars on Now Playing')
                self.playback('paused')
                with deadline(10):
                    origin = ui.state(self.ip)
                    require(origin['menu_id'] == NP, 'missing Shuffle Liked view')
                self.record('shuffle-liked', (12,), None, origin)
        self.playback('playing')
        with deadline(10):
            origin = ui.state(self.ip)
            require(origin['menu_id'] == NP, 'missing Now Playing')
        self.record('liked-now-playing', (12,), None, origin)
        self.playback('paused')
        self.save(complete=True)
        return any(e.get('flagged') for e in self.entries)


def run(device, out, baseline=None):
    require(__debug__, 'common.py requires assertions')
    ip = Guard(device)

    def local_lock(*_):
        return (out/'.snapshot.lock').open('a')

    with (patch.object(ui, 'B', out), patch.object(ui, 'read_snapshot', ip.read),
          patch.object(snapshot, 'open', local_lock, create=True),
          patch.object(shot, 'open', local_lock, create=True)):
        return Sweep(ip, out, baseline).run()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--albums', type=int, required=True, help="Total visible Albums rows")
    args = parser.parse_args()
    if args.albums < 4:
        parser.error("Need at least four album rows")
    global LAST_ALBUM
    LAST_ALBUM = args.albums - 1
    SCREENS[:] = [(name, route, {"albums-middle": LAST_ALBUM // 2,
                                 "albums-end": LAST_ALBUM}.get(name, row))
                  for name, route, row in SCREENS]
    if args.baseline:
        for name in [p+'-'+n for p in ('idle', 'liked') for n, _, _ in SCREENS] + [
                'shuffle-liked', 'liked-now-playing']:
            with Image.open(args.baseline/(name+'.png')) as ref:
                require(ref.size == (320, 240), 'invalid baseline')
                ref.verify()
    args.out.mkdir(parents=True, exist_ok=False)
    with deadline(15):
        shot.video_usb_dir()
        device = ui.IPod()
    with device:
        flagged = run(device, args.out, args.baseline)
    return 1 if flagged else 0


if __name__ == '__main__':
    sys.exit(main())

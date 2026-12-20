#!/usr/bin/env python3
"""Seeded burst run. Reserve exclusive transport and UI access."""
import argparse
from collections import deque
import json
from pathlib import Path
import random
import shutil
import signal
import subprocess
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools.video import common as ui
from tools.video import read_ui_snapshot as snapshot
from tools.video.read_stock_position import positions
from tools.video.xfade_readout import read_pages

MENU, SELECT, PLAY, NEXT, PREV = ui.KEY_MENU, ui.KEY_SELECT, ui.KEY_PLAY, ui.KEY_NEXT, 0x59
MAIN, MUSIC, ARTISTS, ALBUMS, LISTS, SONGS = 0x5e1e, 0x5f78, 0x6385, 0x6382, 0x6387, 0x6381
NONE = 0xffffffff
FOCUS = {MAIN: 0x5f6e, MUSIC: 0x5f74, ARTISTS: 0x5fa6, ALBUMS: 0x5fa4,
         LISTS: 0x5fa1, SONGS: 0x5fa2}
GENERATED = ('On Repeat', 'Repeat Rewind', 'Top Songs', 'Time Capsule', 'Daily Mixes', 'Deep Cuts')
FOLDERS = ('Top Songs', 'Daily Mixes')
ORDER = ('Music', 'Shuffle Liked', 'Recently Added', *GENERATED, 'Shuffle Songs', 'Albums')
MUSIC_ORDER = ('Playlists', 'Artists', 'Albums', 'Songs', 'Liked', 'Genres')
PERIOD = 115
ALBUM_COUNT = 601  # Synthetic fixture


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


class Escape(Exception):
    """Interrupt settling even for transient blocked panes."""


def guarded_read(ip):
    s = snapshot.read_snapshot(ip)
    if (s['popup_flags'] or s['menu_id'] in (0x6016, 0x6018, 0x5f77, 0x6400, 0xfea8)
            or s['np_mode'] != NONE or s['scrub_visible'] or s['focus_id'] == 0x63c4):
        raise Escape(s)
    return s


def lock_file(path, mode):
    # Share an existing reader lock read-only. Reserve exclusive
    # access even if the system lock does not yet exist.
    try:
        return open(path, 'rb')
    except FileNotFoundError:
        return (ROOT/'local/video-snapshot.lock').open(mode)


def timeout(*_):
    raise TimeoutError('UI snapshot exceeded 5 s')


def append(path, record):
    with path.open('a') as stream:
        stream.write(json.dumps(record) + '\n')


class Run:
    def __init__(self, ip, seed, out):
        self.ip, self.seed, self.out = ip, seed, out
        self.usb_errors = []
        self.refused = 0
        self._wrap_transport(ip)
        self.rng = random.Random(seed)
        self.start = self.check_at = time.monotonic()
        self.phase = 'setup'
        self.tail = deque(maxlen=50)
        self.count = 0
        self.rows = {}
        self.last = None
        self.blocked = set()
        self.playing = None
        self.counters = None
        self.before = {}
        self.pending = None
        self.escapes = 0

    def _wrap_transport(self, ip):
        # Reads that fail with a host error are retried until 5 s (a hang).
        # Key and wheel refusals are counted and never resent.
        cdb = getattr(ip, 'cdb', None)
        if cdb is None:
            return
        last_key = [0.0]
        def is_input(data):
            return (len(data) >= 6 and data[0] == 0xF7 and data[1] == 0x42 and
                    ((data[2] == ord('K') and data[5] == 0) or data[2] == ord('W')))
        def guarded(data, rx_len=0, **kw):
            first = None
            # The firmware queue spaces edges 60 ms apart (SNAPPY_INPUT_SPACING_US);
            # pace K/W commands to match so presses are not refused.
            # Input commands only: K reads (byte 5 'Y'/'X') are snapshot/diag reads.
            if is_input(data):
                gap = time.monotonic() - last_key[0]
                if gap < .065:
                    time.sleep(.065 - gap)
                last_key[0] = time.monotonic()
            while True:
                try:
                    return cdb(data, rx_len, **kw)
                except Exception as exc:
                    # CHECK CONDITION with host_status 0 is the snapshot
                    # autosense reply channel, not a failure: pass it through.
                    if type(exc).__name__ != 'SCSIError' or not getattr(exc, 'host_status', 0):
                        raise
                    now = time.monotonic()
                    first = now if first is None else first
                    self.usb_errors.append(dict(t=now-self.start, cdb=bytes(data[:5]).hex(), err=str(exc)))
                    append(self.out/'usb-errors.jsonl', self.usb_errors[-1])
                    # Release 0.8.11 drops ~20/120 key commands at 50 ms
                    # spacing during track loads too (A/B), so drops
                    # are counted, not failures. A hang is >5 s unanswered.
                    if now - first > 5:
                        raise
                    # h=7 on K/W is the input queue REFUSING the command
                    # (snappy_input_push: a key-down while one is pending, a
                    # key-up for a key no longer requested, or a full queue).
                    # The firmware auto-releases held keys after 2.5 s, so a
                    # refused key-up is never stuck. Do not resend keys.
                    if is_input(data):
                        self.refused += 1
                        return b''
                    time.sleep(.3)
        ip.cdb = guarded

    def log(self, **data):
        record = dict(seq=self.count, t=time.monotonic()-self.start, seed=self.seed,
                      phase=self.phase, before=self.before, **data)
        self.count += 1
        self.tail.append(record)
        append(self.out/'inputs.jsonl', record)

    def menu(self, pause=.22):
        self.log(key=MENU, hold_ms=45)
        self.ip.key(MENU, hold_ms=45, pause=pause)

    def state(self):
        # settle and popup rules, inspecting even intermediate samples.
        # Never call common.row here: its keepalive can issue a long Select.
        # 5 s: a Shuffle Songs start (7k-track queue build) can delay one
        # snapshot past 2 s on stock too. The slowest settle is reported.
        t0 = time.monotonic()
        deadline = t0+5
        for _ in range(100):
            remaining = deadline-time.monotonic()
            if remaining <= 0:
                timeout()
            signal.setitimer(signal.ITIMER_REAL, remaining)
            try:
                s = ui.state(self.ip)
            except Escape as exc:
                s = exc.args[0]
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
            if time.monotonic() >= deadline:
                timeout()
            self.before = s
            m, flags = s['menu_id'], s['popup_flags']
            # 5fe5 (bit 5) is the native rating pane. Reject all blocked
            # native panes. star_drawn alone is normal playback decoration.
            if flags & 0x70 or s['np_mode'] not in (NONE, 1, 2, 3) or s['focus_id'] == 0x63c4:
                self.menu()
                raise RuntimeError('rating or blocked native pane')
            if m in (0x6016, 0x6018) and self.pending is not None:
                self.blocked.add(self.pending)
            if (flags or m in (0x6016, 0x6018, 0x5f77, 0x6400, 0xfea8)
                    or s['np_mode'] != NONE or s['scrub_visible']):
                self.escapes += 1
                self.menu()
                continue
            known = m in FOCUS and s['focus_id'] in (m, FOCUS[m])
            filtered = (m, s['focus_id'], s['controller_screen_id']) == (SONGS, 0x5fa3, 0x4112)
            if (known or filtered) and s['selected_row'] != NONE:
                self.max_settle = max(getattr(self, 'max_settle', 0.0), time.monotonic()-t0)
                return s
            self.menu()  # Unknown destinations get Back only.
        timeout()

    def position(self):
        p = positions(self.ip)
        return p['stock_position'], p['stock_duration']

    def moving(self):
        # Infer play state from the stock clock, not from counted Play
        # presses: the device ignores some presses during track loads.
        # Same track and advancing = playing; unchanged = paused. Track
        # changes and loads at position 0 are ambiguous: resample (~6 s).
        a = self.position()
        same = 0
        for _ in range(8):
            time.sleep(.75)
            b = self.position()
            if not (0 <= b[0] <= b[1] < NONE):
                raise RuntimeError('invalid clock')
            if a[1] == b[1] and 0 <= a[0] < b[0]:
                return True
            same = same + 1 if a == b else 0
            if same >= 2 or (same and b[0] > 0):
                return False
            a = b
        raise RuntimeError('playback stalled, failed to pause or invalid clock')

    def health(self):
        self.state()
        pages = read_pages(self.ip)
        fields = ('runway_errors', 'bounds_errors', 'aborts', 'fmt_mismatches',
                  'session_disabled', 'disabled', 'abort_reason')
        counters = {k: page[k] for page in pages for k in fields if k in page}
        append(self.out/'health.jsonl', dict(t=time.monotonic()-self.start, phase=self.phase,
               counters=counters, position=self.position(), playing=self.playing))
        # runway_errors counts crossfades that fell back to gapless because
        # the next track changed mid-capture (snappy.c XFADE_SKIP 17): user
        # skips do that by design. Reported, not a failure.
        # aborts likewise counts fades cancelled by queue replacement, scrub
        # or position jumps (snappy.c xfade_abort_now callers), which this
        # test does on purpose. Both are reported; the rest must not move.
        soft = ('runway_errors', 'aborts')
        self.runway_delta = counters.get('runway_errors', 0) - (self.counters or counters).get('runway_errors', 0)
        self.abort_delta = counters.get('aborts', 0) - (self.counters or counters).get('aborts', 0)
        strict = {k: v for k, v in counters.items() if k not in soft}
        if self.counters is not None:
            base = {k: v for k, v in self.counters.items() if k not in soft}
            require(strict == base, 'audio error counters changed')
        elif 'runway_errors' in counters:
            require(len(counters) == len(fields), 'partial audio counters')
            self.counters = counters
        if self.playing is not None:
            self.playing = self.moving()
            if self.playing:
                require(self.counters is not None, 'audio counters unavailable')

    def ready(self):
        if time.monotonic() >= self.check_at:
            self.check_at = time.monotonic()+5
            self.health()
        return self.state()

    def wait(self, until):
        while time.monotonic() < until:
            if time.monotonic() >= self.check_at:
                self.ready()
            time.sleep(max(0, min(until, self.check_at)-time.monotonic()))

    def wheel(self, menu, delta, pause=.12):
        s = self.ready()
        require(0 < abs(delta) <= 127, 'bad wheel delta')
        if s['menu_id'] != menu:
            # Random fuzz input may outrun a late Menu edge; skip the step.
            require(self.phase == 'fuzz', 'wheel context changed')
            return
        self.log(delta=delta)
        self.ip.scroll(delta, pause=pause)

    def key(self, code, hold=45, source=None):
        s = self.ready()
        m, r = s['menu_id'], s['selected_row']
        if code == MENU:
            self.menu(.13 if m == MAIN else .22)
            return self.state()
        if code == SELECT:
            require(hold == 45 and source == (m, r) and s['backlight'], 'unsafe Select')
            if m == MAIN:
                require(r in self.rows.values() and r < self.last and r not in self.blocked,
                        'protected Main row')
                self.pending = r
                # Shuffle rows start playback themselves (device, albpl3).
                if r in (self.rows.get('Shuffle Liked'), self.rows.get('Shuffle Songs')) and self.playing is not None:
                    self.playing = True
            else:
                require(m in (ARTISTS, LISTS) or
                        (m == MUSIC and r == self.music['Artists']), 'unsafe child')
        else:
            require(code in (PLAY, NEXT, PREV), 'unexpected key')
        escapes = self.escapes
        self.log(key=code, hold_ms=hold)
        refused = self.refused
        self.ip.key(code, hold_ms=hold, pause=.18 if code == SELECT else .012)
        if self.refused != refused:
            # The firmware refused the press (queue busy): nothing happened.
            self.pending = None
            return self.state()
        if code == PLAY and self.playing is not None:
            self.playing = not self.playing
        if code == SELECT:
            try:
                # Shuffle rows build a 7k-track queue before Now Playing shows.
                deadline = time.monotonic()+6  # track loads can delay any Select
                while True:
                    after = self.state()
                    if after['menu_id'] != m or self.escapes != escapes:
                        return after
                    require(time.monotonic() < deadline, 'Select did not leave source')
                    time.sleep(.05)
            finally:
                self.pending = None

    def main(self):
        for _ in range(12):
            s = self.ready()
            if s['menu_id'] == MAIN and s['backlight']:
                return s
            self.menu()
        raise RuntimeError('cannot reach Main')

    def row(self, m, target):
        recent = deque(maxlen=12)
        for _ in range(320):
            s = self.ready()
            require(s['menu_id'] == m, 'list changed')
            diff = target-s['selected_row']
            if not diff:
                # Snapshots can lag a fling; confirm the row is settled.
                time.sleep(.35)
                s = self.ready()
                require(s['menu_id'] == m, 'list changed')
                if s['selected_row'] == target:
                    return s
                continue
            recent.append(diff)
            require(len(recent) < recent.maxlen or len(set(recent)) > 1, 'wheel stalled')
            delta = max(-127, min(127, diff*32))
            # Coarse flings, then wait for a published sample before trimming.
            if abs(diff) > 16:
                for _ in range(min(8, abs(diff)//6)):
                    self.wheel(m, delta, .012)
                time.sleep(.13)
            else:
                self.wheel(m, delta, .16)
        raise RuntimeError(f'unreachable row {target}')

    def discover(self, m, names, tails):
        # Compact v3 has indices, no labels. Single wheel steps can be
        # dropped after a reverse fling, so measure the length instead:
        # fling to the end until the row stops moving twice in a row.
        self.row(m, 0)
        last, still = -1, 0
        for _ in range(40):
            self.wheel(m, 127, .25)
            time.sleep(.3)
            s = self.ready()
            require(s['menu_id'] == m, 'unexpected row order')
            r = s['selected_row']
            still = still + 1 if r == last else 0
            last = r
            if still >= 2:
                break
        require(still >= 2, 'menu end not reached')
        seen = list(range(last+1))
        require(len(seen)-len(names) in tails, 'unexpected menu length')
        if m == MAIN:
            self.last = seen[-1]
        self.row(m, 0)
        return dict(zip(names, seen))

    def choose(self, m, r, expected):
        self.row(m, r)
        s = self.key(SELECT, source=(m, r))
        require(s['menu_id'] == expected, f'unexpected destination {s["menu_id"]:#x}')
        return s

    def choose_any(self, m, r, expected):
        self.row(m, r)
        s = self.key(SELECT, source=(m, r))
        require(s['menu_id'] in expected, f'unexpected destination {s["menu_id"]:#x}')
        return s['menu_id']

    def open(self, name, expected):
        self.main()
        return self.choose(MAIN, self.rows[name], expected)

    def start_queue(self):
        self.playing = None
        self.open('Shuffle Songs', MAIN)
        self.main()
        self.playing = True
        self.health()
        self.check_at = time.monotonic()+5

    def fuzz(self):
        end = time.monotonic()+PERIOD
        while time.monotonic() < end:
            tick = time.monotonic()
            s = self.ready()
            m, r = s['menu_id'], s['selected_row']
            action = self.rng.choice(['wheel']*6 + [MENU, SELECT, NEXT, PREV, PLAY])
            if action == SELECT:
                # Never select a track, shuffle action or arbitrary submenu.
                allowed = m == LISTS or (m == MAIN and r in [self.rows[n] for n in GENERATED]
                                         and r not in self.blocked)
                if allowed and s['backlight']:
                    time.sleep(.13)
                    fresh = self.ready()
                    if (fresh['menu_id'], fresh['selected_row']) == (m, r):
                        self.key(SELECT, source=(m, r))
                elif m == MAIN:
                    self.wheel(m, self.rng.choice((-127, 127)), .01)
                else:
                    self.key(MENU)
            elif action == 'wheel':
                self.wheel(m, self.rng.choice((-127, -64, -32, 32, 64, 127)), .01)
            elif action == PLAY and m != MAIN:
                self.key(MENU)
            else:
                self.key(action)
            self.wait(tick+.049)

    def storm(self):
        self.start_queue()
        start = time.monotonic()
        for i in range(200):
            self.key(NEXT if i < 100 else PREV)
            self.wait(start+PERIOD*(i+1)/200)

    def covers(self):
        start = time.monotonic()
        for i in range(40):
            route = i % 3
            if route == 2:
                self.open('Music', MUSIC)
                self.choose(MUSIC, self.music['Artists'], ARTISTS)
                # Probe the fourth artist. Single-album artists may open Songs.
                if self.choose_any(ARTISTS, 3, (ALBUMS, SONGS)) == SONGS:
                    self.main()  # single-album artist: songs list, nothing to fling
                    self.wait(start+PERIOD*(i+1)/40)
                    continue
            else:
                self.open(('Albums', 'Recently Added')[route], ALBUMS)
            if route == 0:
                target = self.rng.randrange(ALBUM_COUNT)
            else:
                # Recently Added is capped at 15. Artist lists vary in size.
                # Sample the reachable range after a seeded forward burst.
                for _ in range(self.rng.randint(2, 6)):
                    self.wheel(ALBUMS, 127, .04)
                time.sleep(.14)
                end = self.ready()
                require(end['menu_id'] == ALBUMS, 'album list changed')
                target = self.rng.randrange(end['selected_row']+1)
            self.row(ALBUMS, target)
            self.main()
            self.wait(start+PERIOD*(i+1)/40)

    def playlists(self):
        start = time.monotonic()
        for i in range(30):
            name = GENERATED[i % len(GENERATED)]
            m = LISTS if name in FOLDERS else SONGS
            self.open(name, m)
            for _ in range(self.rng.randint(2, 6)):
                self.wheel(m, self.rng.choice((-127, -32, 32, 127)), .06)
            if m == LISTS:
                time.sleep(.18)
                self.choose(m, self.ready()['selected_row'], SONGS)
                self.wheel(SONGS, 127)
            self.main()
            self.wait(start+PERIOD*(i+1)/30)

    def toggles(self):
        start = time.monotonic()
        for i in range(200):
            self.key(PLAY)
            if i % 10 == 9:
                self.key(self.rng.choice((NEXT, PREV)), 1100)
            self.wait(start+PERIOD*(i+1)/200)

    def run(self):
        self.main()
        self.rows = self.discover(MAIN, ORDER, (1, 2))
        self.open('Music', MUSIC)
        self.music = self.discover(MUSIC, MUSIC_ORDER, (0,))
        self.start_queue()
        phases = (self.fuzz, self.storm, self.covers, self.playlists, self.toggles)
        if not GENERATED:  # --layout release: no generated playlist rows
            phases = tuple(p for p in phases if p != self.playlists)
        for phase in phases:
            self.phase = phase.__name__
            phase()
            self.health()
        self.phase = 'finish'
        self.main()
        # Gate: playback still running after the storm, then leave it paused.
        if not self.moving():
            self.key(PLAY); time.sleep(1.5); self.main()
        require(self.moving(), 'playback not running at end')
        self.key(PLAY)
        time.sleep(1.0)
        self.main()
        require(self.moving() is False, 'could not pause at end')
        self.health()
        require(self.state()['menu_id'] == MAIN, 'finish state')


def execute(seed, out):
    if not __debug__:
        raise RuntimeError("UI guards require Python assertions")
    run = None
    result = dict(seed=seed, result='FAIL')
    previous = signal.signal(signal.SIGALRM, timeout)
    try:
        with (patch.object(ui, 'read_snapshot', guarded_read), patch.object(ui, 'B', out),
              patch.object(snapshot, 'open', lock_file, create=True), ui.IPod() as ip):
            run = Run(ip, seed, out)
            run.run()
        with (out/'trace.log').open('w') as log:
            subprocess.run([sys.executable, str(ROOT/'tools/video/read_transition_trace.py'),
                            '--output', str(out/'trace')], stdout=log, stderr=log, check=True)
        result['result'] = 'PASS'
    except (Exception, KeyboardInterrupt) as exc:
        result['error'] = f'{type(exc).__name__}: {exc}'
        import traceback
        (out/'traceback.txt').write_text(traceback.format_exc())
        (out/'last50.json').write_text(json.dumps(list(run.tail) if run else [], indent=2)+'\n')
        try:
            shutil.copyfile(ui.CAM, out/'failure.jpg')
        except OSError as error:
            result['camera_error'] = error.strerror
    finally:
        signal.signal(signal.SIGALRM, previous)
    if run:
        result.update(phase=run.phase, inputs=run.count, seconds=time.monotonic()-run.start,
                      max_settle_s=round(getattr(run, 'max_settle', 0.0), 3),
                      usb_errors=len(run.usb_errors), keys_refused=run.refused, runway_fallbacks=getattr(run, 'runway_delta', 0),
                      fade_aborts=getattr(run, 'abort_delta', 0))
    line = json.dumps(result)
    (out/'result.json').write_text(line+'\n')
    print(line)
    return int(result['result'] != 'PASS')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', type=int, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--layout', choices=('albpl', 'release'), default='albpl',
                        help='release: Main without generated playlist rows (A/B runs)')
    parser.add_argument('--albums', type=int, required=True)
    args = parser.parse_args()
    if args.albums < 4:
        parser.error("Need at least four album rows")
    ALBUM_COUNT = args.albums
    if args.layout == 'release':
        GENERATED = ()
        ORDER = ('Music', 'Shuffle Liked', 'Recently Added', 'Shuffle Songs', 'Albums')
    args.out.mkdir(parents=True, exist_ok=False)
    sys.exit(execute(args.seed, args.out))

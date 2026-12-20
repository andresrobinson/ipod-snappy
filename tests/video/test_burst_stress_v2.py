"""Offline simulation. Never construct a real transport."""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.video import burst_stress_v2 as b


class FakeIPod:
    def __init__(self):
        self.now = 0
        self.playing = False
        self.stack = [(b.MAIN, 0)]
        self.overlay = None
        self.inputs = []
        self.errors = 38
        self.last = 11
        self.stale = None
        self.forced = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def sleep(self, seconds):
        self.now += seconds

    def snapshot(self):
        if self.stale:
            old, self.stale = self.stale, None
            return old
        m, r = self.stack[-1]
        s = dict(menu_id=m, selected_row=r, stable=1, slide=0, dispatch_depth=0,
                 popup_flags=0, np_mode=b.NONE, backlight=1, scrub_visible=0,
                 focus_id=b.FOCUS[m], controller_screen_id=0)
        if m == b.SONGS:
            s.update(focus_id=0x5fa3, controller_screen_id=0x4112)
        return s | (self.overlay or {})

    def scroll(self, delta, pause):
        assert not self.overlay and 0 < abs(delta) <= 127
        m, r = self.stack[-1]
        last = {b.MAIN: self.last, b.MUSIC: 5, b.ARTISTS: 200,
                b.ALBUMS: 601, b.LISTS: 4, b.SONGS: 100}[m]
        self.stack[-1] = (m, max(0, min(last, r+round(delta/32))))
        self.inputs.append(('wheel', delta))
        self.sleep(pause)

    def key(self, code, hold_ms, pause):
        m, r = self.stack[-1]
        self.inputs.append((code, hold_ms))
        self.sleep(pause+hold_ms/1000)
        if self.overlay:
            assert code == b.MENU
            self.overlay = None
        elif code == b.MENU:
            if len(self.stack) > 1:
                self.stack.pop()
        elif code == b.PLAY:
            self.playing = not self.playing
        elif code == b.SELECT:
            assert hold_ms < 400 and (m != b.MAIN or r < self.last)
            self.stale = self.snapshot()
            if self.forced:
                self.overlay = self.forced
                return
            if m == b.MAIN:
                if r == 9:
                    self.playing = True
                    self.overlay = dict(menu_id=0xfea8, np_mode=1)
                    return
                dest = {0: b.MUSIC, 2: b.ALBUMS, 3: b.SONGS, 4: b.SONGS,
                        5: b.LISTS, 6: b.SONGS, 7: b.LISTS, 8: b.SONGS, 10: b.ALBUMS}[r]
            else:
                dest = {b.MUSIC: b.ARTISTS, b.ARTISTS: b.ALBUMS, b.LISTS: b.SONGS}[m]
            self.stack.append((dest, 0))

    def pages(self):
        # Faults are injected as bounds errors; runway fallbacks are reported only.
        return [dict(disabled=False, abort_reason=0), dict(runway_errors=0),
                dict(bounds_errors=self.errors, aborts=0, fmt_mismatches=0, session_disabled=False)]

    def positions(self):
        return dict(stock_position=int(self.now*1000) if self.playing else 0,
                    stock_duration=10000000)


class Guards(unittest.TestCase):
    def setUp(self):
        self.ip = ip = FakeIPod()
        self.out = Path(self.enterContext(TemporaryDirectory()))
        self.memory = self.enterContext(patch.object(FakeIPod, 'read_mem', create=True,
                                                    side_effect=AssertionError('memory read')))
        self.enterContext(patch.object(b.ui, 'IPod', return_value=ip))
        self.enterContext(patch.object(b.time, 'sleep', ip.sleep))
        self.enterContext(patch.object(b.time, 'monotonic', lambda: ip.now))
        self.enterContext(patch.object(b.snapshot, 'read_snapshot', lambda dev: dev.snapshot()))
        self.enterContext(patch.object(b, 'positions', lambda dev: dev.positions()))
        self.enterContext(patch.object(b, 'read_pages', lambda dev: dev.pages()))
        self.enterContext(patch.object(b.ui, 'read_snapshot', b.guarded_read))
        self.enterContext(patch.object(b.ui, 'B', self.out))
        self.trace = self.enterContext(patch.object(b.subprocess, 'run'))
        self.copy = self.enterContext(patch.object(b.shutil, 'copyfile'))
        self.run119 = b.Run(ip, 119, self.out)
        self.run119.rows = dict(zip(b.ORDER, range(11)))
        self.run119.last = ip.last

    def tearDown(self):
        self.memory.assert_not_called()

    def execute(self, status):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(b.execute(119, self.out), status, output.getvalue())
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        self.assertEqual(json.loads(output.getvalue()), json.loads((self.out/'result.json').read_text()))

    def test_complete(self):
        self.execute(0)
        self.trace.assert_called_once()
        self.assertFalse(self.ip.playing)
        self.assertEqual(self.ip.stack[-1][0], b.MAIN)
        events = [json.loads(line) for line in (self.out/'inputs.jsonl').read_text().splitlines()]
        self.assertEqual(len(events), len(self.ip.inputs))
        def keys(phase):
            return [e.get('key') for e in events if e['phase'] == phase]
        self.assertEqual([k for k in keys('storm') if k in (b.NEXT, b.PREV)],
                         [b.NEXT]*100+[b.PREV]*100)
        # Clock-inferred health checks (up to 1.5 s each) cost some input time.
        self.assertTrue(7 <= len(keys('fuzz'))/b.PERIOD <= 15)
        self.assertEqual(keys('toggles').count(b.PLAY), 200)
        self.assertEqual(sum(e.get('hold_ms', 0) > 1000 for e in events), 20)
        self.assertEqual(keys('playlists').count(b.SELECT), 40)
        self.assertEqual(sum(e.get('key') == b.SELECT and e['before']['menu_id'] == b.MAIN
                             for e in events if e['phase'] == 'covers'), 40)
        self.assertTrue(550 < self.ip.now < 660, self.ip.now)

    def test_last_and_settings_below_optional_now_playing(self):
        for last in (11, 12):
            self.ip.last = last
            run = self.run119
            run.rows = run.discover(b.MAIN, b.ORDER, (1, 2))
            self.assertEqual(run.last, last)
            for r in {11, last}:
                self.ip.stack = [(b.MAIN, r)]
                with self.assertRaisesRegex(RuntimeError, 'protected'):
                    run.key(b.SELECT, source=(b.MAIN, r))
        self.assertFalse(any(k == b.SELECT for k, _ in self.ip.inputs))

    def test_after_select_and_cached_origin(self):
        for overlay in [dict(menu_id=0x6016), dict(menu_id=0x5f77), dict(popup_flags=1),
                        dict(np_mode=1), dict(np_mode=2), dict(np_mode=3), dict(menu_id=0x6400)]:
            self.ip.forced = overlay
            self.run119.blocked.clear()
            self.run119.key(b.SELECT, source=(b.MAIN, 0))
            self.assertEqual(self.ip.inputs[-2:], [(b.SELECT, 45), (b.MENU, 45)])
            if overlay.get('menu_id') == 0x6016:
                self.assertIn(0, self.run119.blocked)

    def test_transient_rating_stops_and_saves(self):
        self.ip.overlay = dict(popup_flags=32, stable=0)
        self.execute(1)
        self.assertEqual(self.ip.inputs, [(b.MENU, 45)])
        self.assertEqual(json.loads((self.out/'last50.json').read_text())[0]['key'], b.MENU)
        self.copy.assert_called_once()
        self.trace.assert_not_called()

    def test_stall_and_counter(self):
        run = self.run119
        run.playing = True
        run.health()  # play state is inferred from the clock, not asserted
        self.assertFalse(run.playing)
        self.ip.errors += 1
        with self.assertRaisesRegex(RuntimeError, 'counters'):
            run.health()
        self.assertFalse(self.ip.inputs)

    def test_first_failure_keeps_only_last_50(self):
        def pages():
            if len(self.ip.inputs) >= 60:
                self.ip.errors += 1
            return self.ip.pages()
        with patch.object(b, 'read_pages', lambda ip: pages()):
            self.execute(1)
        tail = json.loads((self.out/'last50.json').read_text())
        self.assertEqual([e['seq'] for e in tail],
                         list(range(len(self.ip.inputs)-50, len(self.ip.inputs))))
        self.assertEqual(self.ip.errors, 39)
        self.copy.assert_called_once()
        self.trace.assert_not_called()

    def test_slow_snapshot(self):
        original = self.ip.snapshot
        def late():
            self.ip.sleep(5.01)
            return original()
        self.ip.snapshot = late
        self.execute(1)
        self.assertFalse(self.ip.inputs)


if __name__ == '__main__':
    unittest.main()

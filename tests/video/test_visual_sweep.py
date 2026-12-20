"""Offline only. Exercise real navigation against a synthetic Video."""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.video import visual_sweep as v


class Fake:
    def __init__(self):
        self.stack = [(v.MAIN, 0)]
        self.status = 'idle'
        self.overlay = {}
        self.checked = False
        self.charge = self.fallback = self.tear = True
        self.lag = 0
        self.inputs = []

    def snapshot(self, ip):
        m, r = self.stack[-1]
        if self.lag:
            self.lag -= 1
            m, r = self.stack[-2]
        self.checked = True
        s = dict(stable=1, slide=0, dispatch_depth=0, popup_flags=0, scrub_visible=0,
                 menu_id=m, selected_row=r, np_mode=v.NONE, focus_id=m, backlight=1,
                 controller_screen_id=0, duration_us=100)
        if m == v.CHARGE:
            s.update(focus_id=0x5fd1)
        if m == v.NP:
            s.update(np_mode=1, focus_id=0x5fce, controller_screen_id=0x4252,
                     canvas_ready=255, body_bits=7, star_pixels_matching=430,
                     star_pixels_expected=430)
        return s | self.overlay

    def scroll(self, delta, pause):
        m, r = self.stack[-1]
        assert self.checked and m not in (v.NP, v.CHARGE, v.SETTINGS)
        self.checked = False
        self.inputs.append(('wheel', m))
        last = {v.MAIN: 11 + (self.status != 'idle'), v.MUSIC: 5, v.ALBUMS: 600}.get(m, 8)
        self.stack[-1] = m, max(0, min(last, r+round(delta/32)))

    def key(self, code, hold_ms):
        m, r = self.stack[-1]
        assert self.checked and hold_ms == 80
        self.checked = False
        self.inputs.append((code, m))
        if code == v.ui.KEY_MENU:
            if len(self.stack) > 1:
                self.stack.pop()
        elif code == v.ui.KEY_PLAY:
            assert m == v.NP
            self.status = 'paused' if self.status == 'playing' else 'playing'
        else:
            assert code == v.ui.KEY_SELECT and m not in (v.NP, v.SONGS, v.SETTINGS)
            if m == v.MAIN and r == 1:
                assert self.status == 'idle'
                self.status = 'playing'
                self.lag = 2
            dest = v.CHILDREN[m][r]
            self.stack.append((dest, v.NONE if dest == v.NP else 0))

    def capture(self, ip, crop):
        m, r = self.stack[-1]
        im = Image.new('RGB', (320, 240), 'white')
        d = ImageDraw.Draw(im)
        if self.status != 'idle':
            d.rectangle((6, 6, 18, 16), fill='blue')
            if self.status == 'paused':
                d.rectangle((11, 6, 13, 16), fill='white')
        if crop[0] == 6:
            return im.crop(crop)
        if m != v.NP:
            h = 54 if m == v.ALBUMS else 24
            y = 24 + min(r, 216//h-1)*h
            d.rectangle((0, y, 308, y+h-1), fill='blue')
            for i in range(24, 240, h):
                d.rectangle((70, i+6, 130, i+20), fill='white' if y == i else 'black')
        if self.charge and crop[1] == 96:
            self.stack.append((v.CHARGE, v.NONE))
            self.charge = False
            return Image.new('RGB', (320, 24), 'red')
        if self.fallback and m == v.MUSIC and self.status == 'paused':
            self.fallback = False
            self.stack = [(v.MAIN, 0), (v.NP, v.NONE)]
        if self.tear and m == v.ALBUMS and crop[3]-crop[1] == 1:
            self.tear = False
            return Image.new('RGB', (crop[2]-crop[0], 1), 'black')
        return im.crop(crop)


class Tests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.fake = Fake()
        for obj, name, value in [(v.shot, 'capture', self.fake.capture),
                                 (v.snapshot, 'read_snapshot', self.fake.snapshot),
                                 (v.time, 'sleep', lambda _: None),
                                 (v.ui, 'IPod', Mock(side_effect=AssertionError('real device')))]:
            p = patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_sweep(self):
        with redirect_stdout(io.StringIO()):
            self.assertFalse(v.run(self.fake, self.out))
        data = json.loads((self.out/'manifest.json').read_text())
        self.assertTrue(data['complete'])
        records = {e['file']: e for e in data['screens']}
        self.assertEqual(len(records), 48)
        self.assertEqual(records['idle-music-albums.png']['torn_marquee'], [0])
        self.assertEqual(records['idle-music-albums.png']['row'], 1)
        self.assertEqual(records['liked-main-end.png']['row'], 12)
        self.assertEqual(records['liked-albums-end.png']['row'], 600)
        self.assertTrue(records['liked-now-playing.png']['playing'])
        self.assertEqual(sum('playing_visit' in e for e in records.values()), 23)
        self.assertTrue(records['liked-settings.png']['playing_visit']['playing'])
        self.assertEqual(records['liked-settings.png']['playback'], 'paused')
        self.assertFalse(self.fake.charge or self.fake.fallback)
        self.assertEqual(self.fake.status, 'paused')
        with Image.open(self.out/'idle-main-top.png') as im:
            self.assertEqual(im.getpixel((0, 96)), (255, 255, 255))
        with Image.open(self.out/'contact-sheet.png') as sheet:
            sheet.verify()

    def test_changed_during_capture(self):
        self.fake.charge = False
        capture = self.fake.capture

        def interrupt(ip, crop):
            band = capture(ip, crop)
            if crop[1] == 96:
                self.fake.stack[-1] = v.MAIN, 1
            return band

        with patch.object(v.shot, 'capture', interrupt), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, 'unexpected input'):
                v.run(self.fake, self.out)
        self.assertEqual(self.fake.inputs, [])

    def test_deadline(self):
        # Exercise a real blocked system call without touching a device.
        with self.assertRaises(TimeoutError), v.deadline(.02):
            v.signal.pause()

    def test_blocked_input(self):
        for overlay in [dict(user_input=True), dict(popup_flags=32), dict(np_mode=2),
                        dict(menu_id=0x6018), dict(scrub_visible=1)]:
            self.fake.overlay = overlay
            with self.assertRaises(RuntimeError), redirect_stdout(io.StringIO()):
                v.run(self.fake, self.out)
        self.assertFalse(self.fake.inputs)

    def test_races(self):
        ip = v.Guard(self.fake)
        with patch.object(v.ui, 'read_snapshot', ip.read):
            ip.wheel = v.MAIN
            ip.read(ip)
            self.fake.stack[-1] = (v.MAIN, 1)
            with self.assertRaises(RuntimeError):
                ip.scroll(32, .4)
            self.fake.stack[-1] = (v.NP, v.NONE)
            ip.active = True
            with self.assertRaises(v.Redirect):
                ip.scroll(32, .4)
            with self.assertRaises(RuntimeError):
                ip.key(v.ui.KEY_SELECT)
            with self.assertRaises(RuntimeError):
                ip.key(v.ui.KEY_SELECT, 700)
            self.assertFalse(self.fake.inputs)

    def test_reads(self):
        error = OSError()
        error.host_status = 7
        device = Mock()
        ip = v.Guard(device)
        read = bytes([247, 66, 75, 0, 0, 89, 0, 0, 0, 0])
        device.cdb.side_effect = [error]*3 + [b'ok']
        self.assertEqual(ip.cdb(read), b'ok')
        with self.assertRaises(RuntimeError):
            ip.cdb(bytes([247, 82])+bytes(8))
        self.assertEqual(device.cdb.call_count, 4)
        device.cdb.side_effect = error
        with self.assertRaises(OSError):
            ip.cdb(read)
        self.assertEqual(device.cdb.call_count, 8)

    def test_diff(self):
        im = Image.new('RGB', (320, 240))
        ref = self.out/'ref.png'
        im.save(ref)
        im.paste('white', (0, 0, 320, 40))
        masks = [(0, 0, 320, 40)]
        diff = self.out/'diff.png'
        im.paste('white', (0, 40, 320, 41))
        result = v.compare(im, ref, masks, diff)
        self.assertEqual(result['changed_percent'], .5)
        self.assertFalse(result['flagged'])
        im.putpixel((0, 41), (1, 2, 3))
        self.assertTrue(v.compare(im, ref, masks, diff)['flagged'])


if __name__ == '__main__':
    unittest.main()
